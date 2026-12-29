from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest
import wp_site_feishu
from feishu_fakes import FakeFeishuClient
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.feishu import config as feishu_config
from wp_site_deploy.feishu.client import FeishuClient


class FakeResponse:
    def __init__(self, payload: Any) -> None:
        self.status_code = 200
        self._payload = payload
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        return self._payload


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError(f"没有配置响应：{method} {url}")
        return self.responses.pop(0)

    def close(self) -> None:
        pass


def _write_config(path: Path, **overrides: str) -> Path:
    row = {name: "" for name in feishu_config.FIELD_NAMES}
    row.update(
        {
            "app_id": "cli_test_app",
            "app_secret": "test-secret-value",
            "base_url": "https://open.feishu.cn/open-apis",
            "spreadsheet_url": "https://sample.feishu.cn/sheets/sht1?sheet=s01",
            "spreadsheet_token": "sht1",
            "sheet_id": "s01",
            "sheet_name": "服务器总表",
            "status_column": "部署状态",
            "pending_value": "待部署",
            "result_column": "部署结果",
            "time_column": "部署时间",
            "notes": "测试配置",
        }
    )
    row.update(overrides)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=list(feishu_config.FIELD_NAMES), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerow(row)
    return path


def _header() -> list[str]:
    return [
        "域名",
        "注册商",
        "数据采集员",
        "模板",
        "服务器",
        "部署状态",
        "部署结果",
        "部署时间",
    ]


def _rows() -> list[list[Any]]:
    return [
        _header(),
        ["example.com", "飞船", "张三", "1.fr", "server1", "待部署", "", ""],
    ]


def _server_config(tmp_path: Path) -> Path:
    path = tmp_path / "server_config.json"
    path.write_text(
        json.dumps({"servers": {"server1": {"ip": "192.0.2.20"}}}),
        encoding="utf-8",
    )
    return path


@pytest.fixture(autouse=True)
def _isolate_config(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(feishu_config, "default_config_path", lambda: tmp_path_factory.mktemp("cfg") / "missing.csv")
    monkeypatch.delenv("FEISHU_CONFIG_PATH", raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)


def test_load_explicit_config_and_mask_secret(tmp_path: Path) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    cfg = feishu_config.load_feishu_config(path)
    assert cfg.path == path
    assert cfg.app_id == "cli_test_app"
    assert cfg.app_secret == "test-secret-value"
    assert cfg.spreadsheet_url == "https://sample.feishu.cn/sheets/sht1?sheet=s01"
    assert cfg.sheet_id == "s01"
    assert cfg.sheet_name == "服务器总表"
    assert cfg.status_column == "部署状态"
    assert cfg.pending_value == "待部署"
    assert cfg.result_column == "部署结果"
    assert cfg.time_column == "部署时间"
    # app_secret 不应出现在 repr/日志文本中
    assert "test-secret-value" not in repr(cfg)


def test_config_path_resolution_and_disable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(path))
    assert feishu_config.resolve_config_path() == path
    assert feishu_config.load_feishu_config().path == path
    disabled = feishu_config.load_feishu_config(disabled=True)
    assert disabled.path is None
    assert disabled.app_id == ""
    with pytest.raises(ConfigError, match="不能同时使用"):
        feishu_config.resolve_config_path(path, disabled=True)
    with pytest.raises(ConfigError, match="不存在"):
        feishu_config.load_feishu_config(tmp_path / "missing.csv")
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(tmp_path / "missing.csv"))
    with pytest.raises(ConfigError, match="不存在"):
        feishu_config.load_feishu_config()


def test_load_default_config_when_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    monkeypatch.setattr(feishu_config, "default_config_path", lambda: path)
    cfg = feishu_config.load_feishu_config()
    assert cfg.path == path
    assert cfg.app_id == "cli_test_app"


def test_config_validation_errors(tmp_path: Path) -> None:
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8-sig")
    with pytest.raises(ConfigError, match="为空"):
        feishu_config.load_feishu_config(empty)

    with pytest.raises(ConfigError, match="缺少必需列"):
        path = tmp_path / "missing-col.csv"
        path.write_text("app_id,base_url\nx,https://open.feishu.cn/open-apis\n", encoding="utf-8-sig")
        feishu_config.load_feishu_config(path)

    with pytest.raises(ConfigError, match="未知列"):
        path = tmp_path / "unknown-col.csv"
        path.write_text("app_id,app_secret,typo\nx,y,z\n", encoding="utf-8-sig")
        feishu_config.load_feishu_config(path)

    with pytest.raises(ConfigError, match="仅支持一行"):
        path = tmp_path / "multi-row.csv"
        path.write_text(
            "app_id,app_secret\na,b\nc,d\n",
            encoding="utf-8-sig",
        )
        feishu_config.load_feishu_config(path)


def test_client_reads_config_credentials_and_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_config(
        tmp_path / "feishu_config.csv",
        base_url="https://example.invalid/open-apis",
    )
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(path))
    session = FakeSession(
        [
            FakeResponse(
                {"code": 0, "tenant_access_token": "t-1", "expire": 7200}
            ),
            FakeResponse(
                {"code": 0, "data": {"properties": {"revision": 1}}}
            ),
        ]
    )
    client = FeishuClient(session=session, sleep=lambda _: None)
    assert client.get_metainfo("sht1")["properties"]["revision"] == 1
    assert session.calls[0]["url"].startswith("https://example.invalid/open-apis/")
    assert session.calls[0]["json"] == {
        "app_id": "cli_test_app",
        "app_secret": "test-secret-value",
    }


def test_client_env_credentials_override_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(path))
    monkeypatch.setenv("FEISHU_APP_ID", "env-app")
    monkeypatch.setenv("FEISHU_APP_SECRET", "env-secret")
    session = FakeSession(
        [
            FakeResponse(
                {"code": 0, "tenant_access_token": "t-1", "expire": 7200}
            ),
            FakeResponse(
                {"code": 0, "data": {"properties": {"revision": 1}}}
            ),
        ]
    )
    client = FeishuClient(session=session, sleep=lambda _: None)
    client.get_metainfo("sht1")
    assert session.calls[0]["json"] == {
        "app_id": "env-app",
        "app_secret": "env-secret",
    }


def test_cli_config_command_masks_secret(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(path))
    code = wp_site_feishu.main(["config"])
    output = capsys.readouterr().out
    assert code == 0
    assert f"飞书配置文件：{path}" in output
    assert "app_id：cli_test_app" in output
    assert "app_secret：已配置" in output
    assert "test-secret-value" not in output
    assert "spreadsheet_url：https://sample.feishu.cn/sheets/sht1?sheet=s01" in output


def test_cli_config_disable_ignores_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(path))
    code = wp_site_feishu.main(["config", "--no-feishu-config"])
    output = capsys.readouterr().out
    assert code == 0
    assert "飞书配置文件：未找到" in output
    assert "app_id：(未配置)" in output


def test_cli_pull_uses_config_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(path))
    client = FakeFeishuClient()
    client.add_sheet("sht1", "s01", title="服务器总表", rows=_rows(), revision=31)
    captured_client_args: list[tuple[Any, ...]] = []

    def fake_build_client(*args: Any, **kwargs: Any) -> FakeFeishuClient:
        captured_client_args.append(args + (kwargs,))
        return client

    monkeypatch.setattr(wp_site_feishu, "build_client", fake_build_client)
    code = wp_site_feishu.main(
        [
            "pull",
            "--server-config",
            str(_server_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "round"),
            "--dry-run",
        ]
    )
    output = capsys.readouterr().out
    assert code == 0
    assert "待部署行：1" in output
    assert "目标子表：服务器总表；revision：31" in output
    assert captured_client_args
    assert not (tmp_path / "round").exists()


def test_cli_pull_explicit_url_overrides_config_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write_config(tmp_path / "feishu_config.csv")
    monkeypatch.setenv(feishu_config.ENV_CONFIG_PATH, str(path))
    client = FakeFeishuClient()
    client.add_sheet("sht1", "s01", title="服务器总表", rows=_rows(), revision=31)
    client.add_sheet(
        "sht2",
        "s02",
        title="另一个表",
        rows=[_header(), ["example.org", "飞船", "李四", "1.fr", "server1", "待部署", "", ""]],
        revision=32,
    )
    monkeypatch.setattr(wp_site_feishu, "build_client", lambda *args, **kwargs: client)
    code = wp_site_feishu.main(
        [
            "pull",
            "--url",
            "https://sample.feishu.cn/sheets/sht2?sheet=s02",
            "--server-config",
            str(_server_config(tmp_path)),
            "--output-dir",
            str(tmp_path / "round"),
            "--dry-run",
        ]
    )
    output = capsys.readouterr().out
    assert code == 0
    assert "目标子表：另一个表；revision：32" in output
