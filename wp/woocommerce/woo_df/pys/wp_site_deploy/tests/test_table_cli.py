from __future__ import annotations

import json
from pathlib import Path

import pytest

import wp_site_table

HEADER = (
    '域名\t注册商\t数据采集员\t模板\t网站标题\t'
    '"mallpay/xpaid品类\r\n限制移除插件2"\t服务器\r\n'
)


def _write_table(path: Path) -> Path:
    path.write_text(
        HEADER
        + "example.com\t飞船\t张三\t1.fr\t\t0\t192.0.2.20\r\n"
        + "example.org\tultahost\t李四\t2.uk\tDemo\t1\t192.0.2.20\r\n",
        encoding="utf-8",
    )
    return path


def _write_context(tmp_path: Path) -> tuple[Path, Path, Path]:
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
    team_json.write_text(
        json.dumps({"张三": "zs", "李四": "ls"}, ensure_ascii=False),
        encoding="utf-8",
    )
    templates = tmp_path / "templates"
    (templates / "1.fr").mkdir(parents=True)
    (templates / "2.uk").mkdir(parents=True)
    return server_config, team_json, templates


def test_table_cli_validate_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _write_table(tmp_path / "table.csv")
    server_config, team_json, templates = _write_context(tmp_path)
    code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--templates-dir",
            str(templates),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "解析行数：2" in captured.out
    assert "服务器：server2" in captured.out
    assert "spaceship=1" in captured.out
    assert "ultahost=1" in captured.out
    assert captured.err == ""


def test_table_cli_validate_reports_invalid_registrar(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "bad.csv"
    table.write_text(
        "域名\t注册商\t服务器\nexample.com\t未知商\t192.0.2.20\n",
        encoding="utf-8",
    )
    code = wp_site_table.main(["validate", "--table", str(table)])
    captured = capsys.readouterr()
    assert code == 1
    assert "注册商无法识别" in captured.err


def test_table_cli_export_writes_json_without_modifying_table(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _write_table(tmp_path / "table.csv")
    original = table.read_bytes()
    output = tmp_path / "out" / "table.normalized.json"
    code = wp_site_table.main(
        [
            "export",
            "--table",
            str(table),
            "--format",
            "json",
            "--output",
            str(output),
        ]
    )
    assert code == 0
    assert table.read_bytes() == original
    records = json.loads(output.read_text(encoding="utf-8"))
    assert [item["domain"] for item in records] == ["example.com", "example.org"]
    assert records[0]["title"] == "example.com"
    assert records[0]["remove_mall"] is False
    assert records[1]["title"] == "Demo"
    assert records[1]["remove_mall"] is True
    assert records[0]["registrar"] == "spaceship"
    assert records[0]["server"] == "192.0.2.20"
    assert capsys.readouterr().err == ""


def test_table_cli_validate_and_export_cf_account_column(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "cf_table.csv"
    table.write_text(
        "域名,CF账号,数据采集员,服务器\n"
        "example.com,account1,张三,192.0.2.20\n"
        "example.org,,李四,192.0.2.20\n",
        encoding="utf-8",
    )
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
    cf_config = tmp_path / "cf_config.json"
    cf_config.write_text(
        json.dumps(
            {"accounts": {"account1": {"cf_api_token": "token-account1"}}}
        ),
        encoding="utf-8",
    )
    team_json = tmp_path / "team.json"
    team_json.write_text(
        json.dumps({"张三": "zs", "李四": "ls"}, ensure_ascii=False),
        encoding="utf-8",
    )
    code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--cf-config",
            str(cf_config),
        ]
    )
    output = capsys.readouterr()
    assert code == 0
    assert "(空白)=1" in output.out
    assert "account1=1" in output.out
    assert output.err == ""

    output_path = tmp_path / "export.json"
    export_code = wp_site_table.main(
        [
            "export",
            "--table",
            str(table),
            "--format",
            "json",
            "--output",
            str(output_path),
        ]
    )
    assert export_code == 0
    records = json.loads(output_path.read_text(encoding="utf-8"))
    assert records[0]["cf_account"] == "account1"
    assert records[1]["cf_account"] == ""

    unknown_table = tmp_path / "unknown_cf.csv"
    unknown_table.write_text(
        "域名,CF账号,服务器\nexample.com,missing-account,192.0.2.20\n",
        encoding="utf-8",
    )
    bad_code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(unknown_table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--cf-config",
            str(cf_config),
        ]
    )
    captured = capsys.readouterr()
    assert bad_code == 1
    assert "CF账号 校验失败" in captured.err
    assert "missing-account" in captured.err
    assert "account1" in captured.err


def test_table_cli_validate_english_headers_reordered_and_decorated_server(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "sites.csv"
    table.write_text(
        "extra,server,domain,user,template,title,remove_mall,registrar\n"
        "ignored,A(192.0.2.20),example.com,张三,1.fr,,0,spaceship\n"
        "ignored,A192.0.2.20,example.org,李四,2.uk,Demo,1,ultahost\n",
        encoding="utf-8-sig",
    )
    server_config, team_json, templates = _write_context(tmp_path)
    code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--team-json",
            str(team_json),
            "--templates-dir",
            str(templates),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "解析行数：2" in captured.out
    assert "服务器：server2" in captured.out
    assert "统一建站主表" in captured.out
    assert "extra" in captured.err and "已忽略" in captured.err


def test_table_cli_uses_deploy_defaults_table_config_and_explicit_override(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "table.csv"
    table.write_text(
        "my_domain,server\nexample.com,A(192.0.2.20)\n",
        encoding="utf-8",
    )
    server_config = tmp_path / "server_config.json"
    server_config.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {
                        "ip": "192.0.2.20",
                        "ip_reverse": "192.0.2.20",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    defaults_cfg = tmp_path / "defaults_table.json"
    defaults_cfg.write_text(
        json.dumps({"columns": {"site_address": "domain"}}), encoding="utf-8"
    )
    explicit_cfg = tmp_path / "explicit_table.json"
    explicit_cfg.write_text(
        json.dumps({"columns": {"my_domain": "domain"}}), encoding="utf-8"
    )
    defaults_file = tmp_path / "deploy_defaults.json"
    defaults_file.write_text(
        json.dumps(
            {
                "version": 1,
                "paths": {"table_config": str(defaults_cfg)},
            }
        ),
        encoding="utf-8",
    )
    base_args = [
        "validate",
        "--table",
        str(table),
        "--server-config",
        str(server_config),
        "--defaults",
        str(defaults_file),
    ]
    code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(table),
            "--server-config",
            str(server_config),
            "--defaults",
            str(defaults_file),
            "--table-config",
            str(explicit_cfg),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "解析行数：1" in captured.out

    code = wp_site_table.main(base_args)
    captured = capsys.readouterr()
    assert code == 1
    assert "缺少必需列" in captured.err


def test_table_cli_validate_missing_explicit_server_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = _write_table(tmp_path / "table.csv")
    code = wp_site_table.main(
        [
            "validate",
            "--table",
            str(table),
            "--server-config",
            str(tmp_path / "missing.json"),
        ]
    )
    assert code == 1
    assert "不存在" in capsys.readouterr().err


def test_table_cli_rejects_legacy_table_format(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    table = tmp_path / "table-old.conf"
    table.write_text(
        "https://www.example.com\t张三\t1.fr\t\t0\t4(192.0.2.20)\n",
        encoding="utf-8",
    )
    code = wp_site_table.main(["validate", "--table", str(table)])
    assert code == 1
    assert "旧格式建站表" in capsys.readouterr().err
