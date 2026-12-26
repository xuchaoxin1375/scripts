from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from wp_site_deploy import remote, stage_cli
from wp_site_deploy.errors import ConfigError, PreflightError, StageError
from wp_site_deploy.logging_utils import StageLogger, setup_logging
from wp_site_deploy.models import DomainRow
from wp_site_deploy.remote import CommandResult, SshTarget
from wp_site_deploy.stages import bt_server


def _logger() -> StageLogger:
    return StageLogger(setup_logging(quiet=True), "TEST")


def _write_table(path: Path, rows: list[str] | None = None) -> Path:
    lines = [
        "domain,registrar,cf_account,user,template,title,remove_mall,server,reverse_server"
    ]
    lines.extend(
        rows
        or [
            "example.com,spaceship,,张三,1.fr,,0,192.0.2.20,",
            "example.org,spaceship,,,1.fr,,0,192.0.2.20,",
        ]
    )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _write_setup(
    tmp_path: Path, rows: list[str] | None = None
) -> tuple[Path, Path, Path]:
    table = _write_table(tmp_path / "sites.csv", rows)
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {
                        "ip": "192.0.2.20",
                        "ip_reverse": "198.51.100.30",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    team_json = tmp_path / "team.json"
    team_json.write_text(json.dumps({"张三": "zs"}), encoding="utf-8")
    return table, server_config, team_json


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_build_prepared_sites_maps_roots_and_skips_missing_user() -> None:
    rows = [
        DomainRow(domain="example.com", user="张三"),
        DomainRow(domain="example.org", user=""),
        DomainRow(domain="example.net", user="李四"),
    ]
    prepared, warnings = bt_server.build_prepared_sites(
        rows,
        sites_home="/www/wwwroot",
        team_mapping={"张三": "zs"},
        php="85",
    )
    assert [item.active for item in prepared] == [True, False, True]
    assert prepared[0].root == "/www/wwwroot/zs/example.com/wordpress"
    assert prepared[2].root == "/www/wwwroot/李四/example.net/wordpress"
    assert prepared[1].result.bt_status == "skipped"
    assert prepared[1].result.note == "missing_user"
    batch = bt_server.render_batch_file(prepared)
    assert (
        batch
        == "example.com,www.example.com|/www/wwwroot/zs/example.com/wordpress|0|0|85\n"
        "example.net,www.example.net|/www/wwwroot/李四/example.net/wordpress|0|0|85\n"
    )
    assert any("缺少人员列" in message for message in warnings)
    assert any("李四" in message for message in warnings)


def test_build_prepared_sites_rejects_relative_sites_home() -> None:
    with pytest.raises(ConfigError, match="绝对路径"):
        bt_server.build_prepared_sites(
            [DomainRow(domain="example.com", user="张三")],
            sites_home="wwwroot",
            team_mapping={},
            php="85",
        )


def test_filter_rows_by_only_and_missing_domain() -> None:
    rows = [
        DomainRow(domain="example.com", user="张三"),
        DomainRow(domain="example.org", user="张三"),
    ]
    assert [row.domain for row in bt_server.filter_rows_by_only(rows, " example.org ")] == [
        "example.org"
    ]
    with pytest.raises(ConfigError, match="missing.example"):
        bt_server.filter_rows_by_only(rows, "example.org,missing.example")


def test_preflight_remote_parses_php_and_checks_root() -> None:
    captured: list[str] = []

    def fake_check_ssh(target: SshTarget, logger: Any) -> None:
        assert target.address == "root@192.0.2.20"

    def fake_run_ssh_script(
        target: SshTarget,
        script: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        captured.append(script)
        return CommandResult(0, ["php=85", "php=74", "php=00"], [])

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(remote, "check_ssh", fake_check_ssh)
    monkeypatch.setattr(remote, "run_ssh_script", fake_run_ssh_script)
    try:
        target = SshTarget(host="192.0.2.20")
        versions = bt_server.preflight_remote(target, _logger(), require_root=True)
        assert versions == ["74", "85"]
        assert 'id -u' in captured[0]
        bt_server.preflight_remote(target, _logger(), require_root=False)
        assert 'id -u' not in captured[1]
    finally:
        monkeypatch.undo()


def test_resolve_remote_php_prefers_installed_and_falls_back() -> None:
    logger = _logger()
    assert bt_server.resolve_remote_php(["74", "85"], "85", logger) == "85"
    assert bt_server.resolve_remote_php(["74", "82"], "8.5", logger) == "82"
    with pytest.raises(PreflightError, match="没有可用 PHP"):
        bt_server.resolve_remote_php([], "85", logger)
    with pytest.raises(ConfigError, match="PHP 版本配置无效"):
        bt_server.resolve_remote_php(["85"], "bad", logger)


def test_actual_results_map_statuses_and_missing_result() -> None:
    prepared, _ = bt_server.build_prepared_sites(
        [
            DomainRow(domain="created.example", user="张三"),
            DomainRow(domain="exists.example", user="张三"),
            DomainRow(domain="failed.example", user="张三"),
            DomainRow(domain="missing.example", user="张三"),
        ],
        sites_home="/www/wwwroot",
        team_mapping={"张三": "zs"},
        php="85",
    )
    lines = [
        "source_domain\ttarget_domain\tuser\tlayer\tstatus\tsite_id\tphp\tpath\tnote\tlog_file",
        "\tcreated.example\t\t\tsuccess\t101\t85\t/www/wwwroot/zs/created.example/wordpress\tcreated\t/tmp/a.log",
        "\texists.example\t\t\tskipped\t102\t85\t/www/wwwroot/zs/exists.example/wordpress\texisting_ok\t",
        "\trepaired.example\t\t\trepaired\t103\t85\t/www/wwwroot/zs/repaired.example/wordpress\t\t",
        "\tfailed.example\t\t\tfailed\t\t85\t/www/wwwroot/zs/failed.example/wordpress\tboom\t/tmp/b.log",
    ]
    bt_server.apply_actual_rows(prepared, "\n".join(lines) + "\n", 1)
    assert [item.result.bt_status for item in prepared] == [
        "created",
        "exists",
        "error",
        "error",
    ]
    assert prepared[0].result.site_id == "101"
    assert prepared[1].result.note == "skipped;existing_ok"
    assert prepared[2].result.note == "boom"
    assert "remote_result_missing" in prepared[3].result.note
    assert "remote_exit=1" in prepared[3].result.note


def test_report_rows_map_readonly_statuses() -> None:
    prepared, _ = bt_server.build_prepared_sites(
        [
            DomainRow(domain="ok.example", user="张三"),
            DomainRow(domain="missing.example", user="张三"),
            DomainRow(domain="bad.example", user="张三"),
        ],
        sites_home="/www/wwwroot",
        team_mapping={"张三": "zs"},
        php="85",
    )
    text = (
        "source_domain\ttarget_domain\tuser\tlayer\tstatus\tsite_id\tphp\tpath\tnote\tlog_file\n"
        "\tok.example\t\t\tok\t1\t85\t/www/wwwroot/zs/ok.example/wordpress\texisting_ok\t\n"
        "\tmissing.example\t\t\tmissing\t\t85\t/www/wwwroot/zs/missing.example/wordpress\t\t\n"
        "\tbad.example\t\t\tconflict\t\t85\t/www/wwwroot/zs/bad.example/wordpress\tpath_mismatch\t\n"
    )
    bt_server.apply_report_rows(prepared, text)
    assert [item.result.bt_status for item in prepared] == [
        "exists",
        "skipped",
        "error",
    ]
    assert prepared[0].result.note == "ok;existing_ok"
    assert "conflict" in prepared[2].result.note


def test_bt_server_dry_run_uploads_batch_and_runs_remote_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_setup(tmp_path)
    uploaded: list[tuple[str, str]] = []
    scripts: list[str] = []
    commands: list[str] = []

    def fake_run_ssh_script(
        target: SshTarget,
        script: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        scripts.append(script)
        if script.startswith("set -eu"):
            assert "btpython" in script
            return CommandResult(0, ["php=85"], [])
        if "--dry-run" in script:
            return CommandResult(
                0,
                [
                    (
                        "example.com,www.example.com|"
                        "/www/wwwroot/zs/example.com/wordpress|0|0|85"
                    )
                ],
                [],
            )
        return CommandResult(0, [], [])

    def fake_run_ssh_command(
        target: SshTarget,
        command: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        commands.append(command)
        if command.startswith("mktemp"):
            return CommandResult(0, ["/tmp/bt-server-stage.test"], [])
        return CommandResult(0, [], [])

    def fake_upload(
        target: SshTarget,
        local_path: str | Path,
        remote_path: str,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> None:
        uploaded.append((Path(local_path).name, remote_path))

    monkeypatch.setattr(remote, "check_ssh", lambda *a, **k: None)
    monkeypatch.setattr(remote, "run_ssh_script", fake_run_ssh_script)
    monkeypatch.setattr(remote, "run_ssh_command", fake_run_ssh_command)
    monkeypatch.setattr(remote, "upload_file", fake_upload)

    result_csv = tmp_path / "dry-result.csv"
    code = stage_cli.main(
        [
            "bt-server",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--remote-run-dir",
            "/www/bt_server/test",
            "--dry-run",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 0
    assert any("create_baota_sites.py" in remote_path for _, remote_path in uploaded)
    dry_commands = [script for script in scripts if "--dry-run" in script]
    assert len(dry_commands) == 1
    assert "/usr/bin/btpython" in dry_commands[0]
    assert "--new-site" in dry_commands[0]
    assert "--state-dir /www/bt_server/test/state" in dry_commands[0]
    assert any(command.startswith("rm -rf -- /tmp/bt-server-stage.test") for command in commands)
    assert not result_csv.exists()


def test_bt_server_create_uploads_executes_downloads_and_writes_result_csv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_setup(tmp_path)
    uploaded: dict[str, str] = {}
    scripts: list[str] = []
    results_header = (
        "source_domain\ttarget_domain\tuser\tlayer\tstatus\tsite_id\tphp\tpath\tnote\tlog_file"
    )
    results_body = (
        results_header
        + "\n\texample.com\t\t\tsuccess\t201\t85\t"
        "/www/wwwroot/zs/example.com/wordpress\tcreated\t"
        "/www/bt_server/test/baota_site_create_logs_x/example.com.log\n"
    )

    def fake_run_ssh_script(
        target: SshTarget,
        script: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        scripts.append(script)
        if script.startswith("set -eu"):
            return CommandResult(0, ["php=85"], [])
        return CommandResult(0, [], [])

    def fake_upload(
        target: SshTarget,
        local_path: str | Path,
        remote_path: str,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> None:
        source = Path(local_path)
        uploaded[remote_path] = (
            source.read_text(encoding="utf-8") if source.suffix == ".txt" else "script"
        )

    def fake_download(
        target: SshTarget,
        remote_path: str,
        local_path: str | Path,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> Path:
        destination = Path(local_path)
        assert remote_path == "/www/bt_server/test/results.tsv"
        destination.write_text(results_body, encoding="utf-8")
        return destination

    monkeypatch.setattr(remote, "check_ssh", lambda *a, **k: None)
    monkeypatch.setattr(remote, "run_ssh_script", fake_run_ssh_script)
    monkeypatch.setattr(remote, "upload_file", fake_upload)
    monkeypatch.setattr(remote, "download_file", fake_download)

    result_csv = tmp_path / "result.csv"
    code = stage_cli.main(
        [
            "bt-server",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--remote-run-dir",
            "/www/bt_server/test",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 0
    assert "/www/bt_server/test/sites.txt" in uploaded
    assert (
        uploaded["/www/bt_server/test/sites.txt"]
        == "example.com,www.example.com|"
        "/www/wwwroot/zs/example.com/wordpress|0|0|85\n"
    )
    assert "/www/bt_server/test/create_baota_sites.py" in uploaded
    run_commands = [
        script
        for script in scripts
        if "/usr/bin/btpython" in script and "--batch-file" in script
    ]
    assert len(run_commands) == 1
    assert "--new-site" in run_commands[0]
    assert "--state-dir /www/bt_server/test/state" in run_commands[0]
    assert "--results /www/bt_server/test/results.tsv" in run_commands[0]
    rows = _read_csv(result_csv)
    assert [(row["target_domain"], row["bt_status"]) for row in rows] == [
        ("example.com", "created"),
        ("example.org", "skipped"),
    ]
    assert rows[0]["site_id"] == "201"
    assert rows[0]["php"] == "85"
    assert rows[0]["path"] == "/www/wwwroot/zs/example.com/wordpress"
    assert rows[0]["log_file"].endswith("example.com.log")
    assert rows[0]["server"] == "server2"
    assert rows[1]["note"] == "missing_user"


def test_bt_server_failed_remote_still_writes_error_result_csv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_setup(
        tmp_path,
        ["example.com,spaceship,,张三,1.fr,,0,192.0.2.20,"],
    )

    def fake_run_ssh_script(
        target: SshTarget,
        script: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        if script.startswith("set -eu"):
            return CommandResult(0, ["php=85"], [])
        if "/usr/bin/btpython" in script:
            return CommandResult(1, [], ["conflict"])
        return CommandResult(0, [], [])

    def fake_upload(*args: Any, **kwargs: Any) -> None:
        return None

    def fake_download(
        target: SshTarget,
        remote_path: str,
        local_path: str | Path,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> Path:
        raise StageError("missing results")

    monkeypatch.setattr(remote, "check_ssh", lambda *a, **k: None)
    monkeypatch.setattr(remote, "run_ssh_script", fake_run_ssh_script)
    monkeypatch.setattr(remote, "upload_file", fake_upload)
    monkeypatch.setattr(remote, "download_file", fake_download)

    result_csv = tmp_path / "failed.csv"
    code = stage_cli.main(
        [
            "bt-server",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--remote-run-dir",
            "/www/bt_server/test",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 1
    rows = _read_csv(result_csv)
    assert rows[0]["bt_status"] == "error"
    assert "remote_result_missing" in rows[0]["note"]
    assert "remote_exit=1" in rows[0]["note"]


def test_bt_server_report_reads_remote_tsv_without_persistent_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_setup(
        tmp_path,
        ["example.com,spaceship,,张三,1.fr,,0,192.0.2.20,"],
    )
    uploaded: list[str] = []
    header = (
        "source_domain\ttarget_domain\tuser\tlayer\tstatus\tsite_id\tphp\tpath\tnote\tlog_file"
    )
    report_rows = (
        header
        + "\n\texample.com\t\t\tok\t301\t85\t"
        "/www/wwwroot/zs/example.com/wordpress\texisting_ok\t\n"
    )

    def fake_run_ssh_script(
        target: SshTarget,
        script: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        if script.startswith("set -eu"):
            return CommandResult(0, ["php=85"], [])
        if "--report" in script:
            return CommandResult(
                0, [str(line) for line in report_rows.splitlines()], []
            )
        return CommandResult(0, [], [])

    def fake_upload(
        target: SshTarget,
        local_path: str | Path,
        remote_path: str,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> None:
        uploaded.append(remote_path)

    monkeypatch.setattr(remote, "check_ssh", lambda *a, **k: None)
    monkeypatch.setattr(remote, "run_ssh_script", fake_run_ssh_script)
    monkeypatch.setattr(remote, "upload_file", fake_upload)

    def fake_run_ssh_command(
        target: SshTarget,
        command: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        if command.startswith("mktemp"):
            return CommandResult(0, ["/tmp/bt-server-stage.r"], [])
        return CommandResult(0, [], [])

    monkeypatch.setattr(remote, "run_ssh_command", fake_run_ssh_command)
    monkeypatch.setattr(remote, "upload_file", fake_upload)

    result_csv = tmp_path / "report.csv"
    code = stage_cli.main(
        [
            "bt-server",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--remote-run-dir",
            "/www/bt_server/test",
            "--report",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 0
    assert any(path.startswith("/tmp/bt-server-stage.r/") for path in uploaded)
    assert not any("/www/bt_server/test/" in path for path in uploaded)
    rows = _read_csv(result_csv)
    assert rows[0]["bt_status"] == "exists"
    assert rows[0]["site_id"] == "301"
    assert rows[0]["note"] == "ok;existing_ok"


def _write_multi_server_setup(
    tmp_path: Path, rows: list[str]
) -> tuple[Path, Path, Path]:
    table = _write_table(tmp_path / "sites.csv", rows)
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {
                        "ip": "192.0.2.20",
                        "ip_reverse": "198.51.100.30",
                    },
                    "server3": {
                        "ip": "192.0.2.30",
                        "ip_reverse": "198.51.100.31",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    team_json = tmp_path / "team.json"
    team_json.write_text(json.dumps({"张三": "zs"}), encoding="utf-8")
    return table, server_config, team_json


def test_bt_server_multi_server_groups_batches_php_and_result_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_multi_server_setup(
        tmp_path,
        [
            "example.com,spaceship,,张三,1.fr,,0,192.0.2.20,",
            "example.org,spaceship,,张三,1.fr,,0,192.0.2.30,",
            "example.net,spaceship,,张三,1.fr,,0,192.0.2.20,",
        ],
    )
    uploaded: dict[str, dict[str, str]] = {}
    preflight_hosts: list[str] = []
    results_header = (
        "source_domain\ttarget_domain\tuser\tlayer\tstatus\tsite_id\tphp\tpath\tnote\tlog_file"
    )
    remote_results = {
        "192.0.2.20": (
            results_header
            + "\n\texample.com\t\t\tsuccess\t201\t85\t"
            "/www/wwwroot/zs/example.com/wordpress\tcreated\t\n"
            + "\texample.net\t\t\tsuccess\t202\t85\t"
            "/www/wwwroot/zs/example.net/wordpress\tcreated\t\n"
        ),
        "192.0.2.30": (
            results_header
            + "\n\texample.org\t\t\tsuccess\t301\t74\t"
            "/www/wwwroot/zs/example.org/wordpress\tcreated\t\n"
        ),
    }

    def fake_run_ssh_script(
        target: SshTarget,
        script: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        if script.startswith("set -eu"):
            preflight_hosts.append(target.host or "")
            if target.host == "192.0.2.20":
                return CommandResult(0, ["php=85"], [])
            return CommandResult(0, ["php=74"], [])
        return CommandResult(0, [], [])

    def fake_upload(
        target: SshTarget,
        local_path: str | Path,
        remote_path: str,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> None:
        source = Path(local_path)
        content = (
            source.read_text(encoding="utf-8")
            if source.suffix == ".txt"
            else "script"
        )
        uploaded.setdefault(target.host or "", {})[remote_path] = content

    def fake_download(
        target: SshTarget,
        remote_path: str,
        local_path: str | Path,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> Path:
        destination = Path(local_path)
        destination.write_text(
            remote_results[target.host or ""], encoding="utf-8"
        )
        return destination

    monkeypatch.setattr(remote, "check_ssh", lambda *a, **k: None)
    monkeypatch.setattr(remote, "run_ssh_script", fake_run_ssh_script)
    monkeypatch.setattr(remote, "upload_file", fake_upload)
    monkeypatch.setattr(remote, "download_file", fake_download)

    result_csv = tmp_path / "multi-result.csv"
    code = stage_cli.main(
        [
            "bt-server",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--remote-run-dir",
            "/www/bt_server/test",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 0
    assert preflight_hosts == ["192.0.2.20", "192.0.2.30"]
    server2_batch = uploaded["192.0.2.20"]["/www/bt_server/test/sites.txt"]
    server3_batch = uploaded["192.0.2.30"]["/www/bt_server/test/sites.txt"]
    assert "example.com,www.example.com|" in server2_batch
    assert "example.net,www.example.net|" in server2_batch
    assert "example.org" not in server2_batch
    assert all(line.endswith("|85") for line in server2_batch.splitlines())
    assert "example.org,www.example.org|" in server3_batch
    assert "example.com" not in server3_batch
    assert "example.net" not in server3_batch
    assert all(line.endswith("|74") for line in server3_batch.splitlines())
    rows = _read_csv(result_csv)
    assert [(row["target_domain"], row["server"], row["bt_status"], row["php"]) for row in rows] == [
        ("example.com", "server2", "created", "85"),
        ("example.org", "server3", "created", "74"),
        ("example.net", "server2", "created", "85"),
    ]


def test_bt_server_multi_server_preflight_failure_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, server_config, team_json = _write_multi_server_setup(
        tmp_path,
        [
            "example.com,spaceship,,张三,1.fr,,0,192.0.2.20,",
            "example.org,spaceship,,张三,1.fr,,0,192.0.2.30,",
        ],
    )
    uploaded_hosts: list[str] = []
    results_header = (
        "source_domain\ttarget_domain\tuser\tlayer\tstatus\tsite_id\tphp\tpath\tnote\tlog_file"
    )

    def fake_run_ssh_script(
        target: SshTarget,
        script: str,
        logger: Any,
        *,
        timeout: float = 0,
        check: bool = True,
    ) -> CommandResult:
        if script.startswith("set -eu"):
            if target.host == "192.0.2.30":
                raise StageError("远端脚本失败：btpython missing")
            return CommandResult(0, ["php=85"], [])
        return CommandResult(0, [], [])

    def fake_upload(
        target: SshTarget,
        local_path: str | Path,
        remote_path: str,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> None:
        uploaded_hosts.append(target.host or "")

    def fake_download(
        target: SshTarget,
        remote_path: str,
        local_path: str | Path,
        logger: Any,
        *,
        timeout: float = 0,
    ) -> Path:
        destination = Path(local_path)
        destination.write_text(
            results_header
            + "\n\texample.com\t\t\tsuccess\t201\t85\t"
            "/www/wwwroot/zs/example.com/wordpress\tcreated\t\n",
            encoding="utf-8",
        )
        return destination

    monkeypatch.setattr(remote, "check_ssh", lambda *a, **k: None)
    monkeypatch.setattr(remote, "run_ssh_script", fake_run_ssh_script)
    monkeypatch.setattr(remote, "upload_file", fake_upload)
    monkeypatch.setattr(remote, "download_file", fake_download)

    result_csv = tmp_path / "multi-failed.csv"
    code = stage_cli.main(
        [
            "bt-server",
            "--no-defaults",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--remote-run-dir",
            "/www/bt_server/test",
            "--result-csv",
            str(result_csv),
        ]
    )
    assert code == 1
    assert set(uploaded_hosts) == {"192.0.2.20"}
    rows = _read_csv(result_csv)
    by_domain = {row["target_domain"]: row for row in rows}
    assert by_domain["example.com"]["server"] == "server2"
    assert by_domain["example.com"]["bt_status"] == "created"
    assert by_domain["example.org"]["server"] == "server3"
    assert by_domain["example.org"]["bt_status"] == "error"
    assert by_domain["example.org"]["note"].startswith("preflight_failed;")
    assert "远端建站环境预检失败" in by_domain["example.org"]["note"]
    assert "btpython missing" in by_domain["example.org"]["note"]


def test_bt_server_parser_requires_table_and_excludes_dry_run_report(
    tmp_path: Path,
) -> None:
    parser = stage_cli.build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["bt-server"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc2:
        parser.parse_args(
            ["bt-server", "--table", str(tmp_path / "t.csv"), "--dry-run", "--report"]
        )
    assert exc2.value.code == 2
    args = parser.parse_args(["bt-server", "--table", str(tmp_path / "t.csv")])
    assert args.table.endswith("t.csv")
