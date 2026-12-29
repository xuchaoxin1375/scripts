from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from wp_site_deploy import config, paths
from wp_site_deploy.errors import ConfigError
from wp_site_deploy.models import DomainRow
from wp_site_deploy.server_config_csv import COLUMN_NAMES


def _write_server_csv(
    path: Path,
    rows: list[dict[str, Any]],
    *,
    encoding: str = "utf-8-sig",
) -> Path:
    with path.open("w", encoding=encoding, newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=list(COLUMN_NAMES),
            restval="",
            extrasaction="raise",
            lineterminator="\n",
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def test_load_server_config_csv_full_fields(tmp_path: Path) -> None:
    path = _write_server_csv(
        tmp_path / "servers.csv",
        [
            {
                "type": "default",
                "name": "default",
                "comment": "默认值",
                "bt_ssl": "true",
                "ssh_port": "22022",
                "mysql_root_localhost": "root",
                "mysql_root_password": "mysql-default",
                "mysql_root_all": "rootx",
                "mysql_port": "3306",
                "cf_ssl_mode": "flexible",
                "cf_security_mode": "1",
                "cf_default_forward_email": "default@example.com",
            },
            {
                "type": "server",
                "name": "server2",
                "comment": "主站服务器",
                "ip": "192.0.2.20",
                "ip_reverse": "198.51.100.30",
                "ssh_user": "root",
                "ssh_port": "2222",
                "ssh_password": "ssh-secret",
                "ssh_manage_mode": "ssh.service",
                "bt_ssl": "true",
                "bt_panel": "https://192.0.2.20:8888/entry",
                "bt_key": "bt-key",
                "bt_account": "acct",
                "bt_password": "bt-pass",
                "mysql_root_localhost": "root",
                "mysql_root_password": "mysql-root",
                "mysql_root_all": "rootx",
                "mysql_root_all_password": "mysql-all",
                "mysql_port": "3306",
                "openlist_enable": "true",
                "openlist_port": "5244",
                "openlist_admin": "admin",
                "openlist_password": "ol-pass",
                "openlist_config_file": "/opt/openlist/data/config.json",
                "cf_api_email": "cf@example.com",
                "cf_api_key": "cf-key",
                "cf_is_global_key": "false",
            },
            {
                "type": "server",
                "name": "legacy",
                "ip": "192.0.2.21",
            },
            {
                "type": "vps",
                "name": "vps1",
                "comment": "反代",
                "ips": "198.51.100.30;198.51.100.31",
                "ssh_user": "ops",
                "ssh_port": "2200",
                "ssh_password": "vps-pass",
                "ssh_manage_mode": "ssh.service",
                "bt_ssl": "false",
                "bt_key": "vps-bt-key",
                "nginx_prefix": "/etc/nginx",
            },
            {
                "type": "vps",
                "name": "vps2",
                "ips": "198.51.100.40,198.51.100.41",
            },
        ],
    )

    loaded = config.load_server_config(path)

    assert loaded["default"] == {
        "comment": "默认值",
        "bt_ssl": True,
        "ssh": {"port": "22022"},
        "mysql": {
            "root_localhost": "root",
            "root_password": "mysql-default",
            "root_all": "rootx",
            "mysql_port": "3306",
        },
        "cf": {
            "ssl_mode": "flexible",
            "security_mode": 1,
            "default_forward_email": "default@example.com",
        },
    }
    assert list(loaded["servers"]) == ["server2", "legacy"]
    assert loaded["servers"]["server2"] == {
        "comment": "主站服务器",
        "ip": "192.0.2.20",
        "ip_reverse": "198.51.100.30",
        "ssh": {
            "user": "root",
            "password": "ssh-secret",
            "ssh_manage_mode": "ssh.service",
            "port": "2222",
        },
        "bt": {
            "bt_ssl": True,
            "bt_panel": "https://192.0.2.20:8888/entry",
            "bt_key": "bt-key",
            "bt_account": "acct",
            "bt_password": "bt-pass",
        },
        "mysql": {
            "root_localhost": "root",
            "root_password": "mysql-root",
            "root_all": "rootx",
            "root_all_password": "mysql-all",
            "port": "3306",
        },
        "openlist": {
            "enable": True,
            "port": "5244",
            "admin": "admin",
            "password": "ol-pass",
            "config_file": "/opt/openlist/data/config.json",
        },
        "cf_account": {
            "cf_api_email": "cf@example.com",
            "cf_api_key": "cf-key",
            "is_global_key": False,
        },
    }
    assert loaded["servers"]["legacy"] == {"ip": "192.0.2.21"}
    assert loaded["vps"]["vps_set"]["vps1"] == {
        "comment": "反代",
        "ips": ["198.51.100.30", "198.51.100.31"],
        "ssh": {
            "user": "ops",
            "password": "vps-pass",
            "ssh_manage_mode": "ssh.service",
            "port": "2200",
        },
        "nginx": {"prefix": "/etc/nginx"},
        "bt": {"bt_ssl": False, "bt_key": "vps-bt-key"},
    }
    assert loaded["vps"]["vps_set"]["vps2"]["ips"] == [
        "198.51.100.40",
        "198.51.100.41",
    ]

    server = config.resolve_server(loaded, "server2")
    assert server.ip == "192.0.2.20"
    assert server.reverse_ip == "198.51.100.30"
    assert server.ssh_user == "root"
    assert server.ssh_port == 2222
    assert server.bt_panel == "https://192.0.2.20:8888/entry"
    assert server.bt_key == "bt-key"

    vps = config.find_vps_for_ip(loaded, "198.51.100.31")
    assert vps is not None
    assert vps.name == "vps1"
    assert vps.ssh_user == "ops"
    assert vps.ssh_port == 2200
    assert vps.nginx_prefix == "/etc/nginx"

    rows = [
        DomainRow(domain="example.com", server="server2", has_server_column=True)
    ]
    resolved = config.resolve_site_server(rows, loaded)
    targets = config.resolve_reverse_targets(rows, resolved, loaded)
    assert resolved.name == "server2"
    assert targets[0].ip == "198.51.100.30"
    assert targets[0].vps is not None
    assert targets[0].vps.name == "vps1"
    assert rows[0].reverse_ip == "198.51.100.30"


def test_load_server_config_csv_accepts_gbk_and_type_alias(
    tmp_path: Path,
) -> None:
    path = tmp_path / "servers.csv"
    path.write_bytes(
        (
            "type,name,comment,ip\n"
            "servers,server1,中文备注,192.0.2.20\n"
            "vps_set,vps1,反代备注,\n"
            "default,default,默认备注,\n"
        ).encode("gbk")
    )
    loaded = config.load_server_config(path)
    assert loaded["servers"]["server1"]["comment"] == "中文备注"
    assert loaded["vps"]["vps_set"]["vps1"]["comment"] == "反代备注"
    assert loaded["default"]["comment"] == "默认备注"


def test_load_server_config_csv_errors(tmp_path: Path) -> None:
    cases = [
        ("empty", "", "缺少表头行"),
        ("missing-type", "name,ip\ns1,192.0.2.20\n", "缺少必需列：type"),
        ("unknown-column", "type,name,foo\nserver,s1,x\n", "未知列：foo"),
        ("duplicate-column", "type,name,ip,ip\nserver,s1,192.0.2.20,192.0.2.21\n", "重复列：ip"),
        ("empty-header", "type,name,\nserver,s1,\n", "表头存在空列名"),
        ("unknown-type", "type,name\nrouter,s1\n", "未知 type"),
        ("missing-name", "type,name,ip\nserver,,192.0.2.20\n", "缺少 name"),
        (
            "duplicate-server",
            "type,name,ip\nserver,s1,192.0.2.20\nserver,s1,192.0.2.21\n",
            "服务器名称重复",
        ),
        (
            "duplicate-default",
            "type,name,bt_ssl\ndefault,default,true\ndefault,default,false\n",
            "多行 type=default",
        ),
        (
            "default-name",
            "type,name,bt_ssl\ndefault,other,true\n",
            "name 必须留空或填写 default",
        ),
        (
            "invalid-bool",
            "type,name,bt_ssl\nserver,s1,maybe\n",
            "不是合法布尔值",
        ),
        (
            "invalid-port",
            "type,name,ssh_port\nserver,s1,70000\n",
            "不是有效端口",
        ),
        (
            "invalid-int",
            "type,name,cf_security_mode\ndefault,default,abc\n",
            "不是合法整数",
        ),
        (
            "disallowed-column",
            "type,name,ip\nvps,v1,192.0.2.20\n",
            "type=vps 不支持列：ip",
        ),
        (
            "extra-cells",
            "type,name\nserver,s1,extra\n",
            "字段数（3）多于表头（2）",
        ),
    ]
    for case_name, content, expected in cases:
        path = tmp_path / f"{case_name}.csv"
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ConfigError, match=expected):
            config.load_server_config(path)


def test_default_server_config_prefers_csv_then_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = tmp_path / "deploy_configs"
    config_dir.mkdir()
    monkeypatch.setenv("DEPLOY_CONFIGS", str(config_dir))

    json_path = config_dir / "server_config.json"
    json_path.write_text(
        json.dumps({"servers": {"json-server": {"ip": "192.0.2.30"}}}),
        encoding="utf-8",
    )
    csv_path = _write_server_csv(
        config_dir / "servers.csv",
        [{"type": "server", "name": "csv-server", "ip": "192.0.2.20"}],
    )

    assert config.resolve_server_config_path(None) == csv_path
    loaded_csv = config.load_server_config(config.resolve_server_config_path(None))
    assert list(loaded_csv["servers"]) == ["csv-server"]

    csv_path.unlink()
    assert config.resolve_server_config_path(None) == json_path
    loaded_json = config.load_server_config(config.resolve_server_config_path(None))
    assert list(loaded_json["servers"]) == ["json-server"]

    json_path.unlink()
    with pytest.raises(ConfigError, match="未找到服务器配置文件") as exc_info:
        config.resolve_server_config_path(None)
    assert "servers.csv" in str(exc_info.value)
    assert "server_config.json" in str(exc_info.value)

    # 显式路径按扩展名加载，不依赖默认发现顺序。
    explicit_json = _write_json(
        tmp_path / "explicit.json",
        {"servers": {"explicit": {"ip": "192.0.2.40"}}},
    )
    explicit_csv = _write_server_csv(
        tmp_path / "explicit.csv",
        [{"type": "server", "name": "explicit-csv", "ip": "192.0.2.41"}],
    )
    assert list(config.load_server_config(explicit_json)["servers"]) == ["explicit"]
    assert list(config.load_server_config(explicit_csv)["servers"]) == [
        "explicit-csv"
    ]


def _write_json(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_template_servers_csv_loads() -> None:
    template = paths.REPO_ROOT / "Config/deploy_configs_templates/servers.csv"
    loaded = config.load_server_config(template)
    assert "default" in loaded
    assert "server1" in loaded["servers"]
    assert "vps1" in loaded["vps"]["vps_set"]
    assert config.resolve_server(loaded, "server1").ip == "192.0.2.20"
    vps = config.find_vps_for_ip(loaded, "198.51.100.30")
    assert vps is not None
    assert vps.name == "vps1"
    assert vps.nginx_prefix == "/etc/nginx"
