from __future__ import annotations

import json
from pathlib import Path

import pytest

from wp_site_deploy.config import (
    find_vps_for_ip,
    load_team_mapping,
    resolve_server,
)
from wp_site_deploy.errors import ConfigError


def _write_config(tmp_path: Path) -> Path:
    path = tmp_path / "server_config.json"
    path.write_text(
        json.dumps(
            {
                "servers": {
                    "server2": {
                        "ip": "192.0.2.20",
                        "ip_reverse": "198.51.100.30",
                        "ssh": {"user": "root", "port": "2222"},
                        "bt": {"bt_panel": "http://192.0.2.20:8888/secret", "bt_key": "key"},
                    },
                    "legacy": {
                        "ip": "192.0.2.21",
                        "bt_panel": "http://192.0.2.21:8888",
                        "bt_key": "legacy-key",
                    },
                },
                "vps": {
                    "vps_set": {
                        "vps1": {
                            "ips": ["198.51.100.30"],
                            "ssh": {"user": "ops", "port": "2200"},
                            "nginx": {"prefix": "/etc/nginx"},
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def test_resolve_server_and_vps(tmp_path: Path) -> None:
    config = json.loads(_write_config(tmp_path).read_text(encoding="utf-8"))
    server = resolve_server(config, "server2")
    assert server.ip == "192.0.2.20"
    assert server.reverse_ip == "198.51.100.30"
    assert server.ssh_user == "root"
    assert server.ssh_port == 2222
    assert server.bt_panel == "http://192.0.2.20:8888/secret"
    assert server.bt_key == "key"

    vps = find_vps_for_ip(config, "198.51.100.30")
    assert vps is not None
    assert vps.name == "vps1"
    assert vps.ssh_user == "ops"
    assert vps.ssh_port == 2200
    assert vps.nginx_prefix == "/etc/nginx"


def test_resolve_legacy_bt_fields(tmp_path: Path) -> None:
    config = json.loads(_write_config(tmp_path).read_text(encoding="utf-8"))
    server = resolve_server(config, "legacy")
    assert server.reverse_ip == "192.0.2.21"
    assert server.bt_panel == "http://192.0.2.21:8888"
    assert server.bt_key == "legacy-key"


def test_resolve_server_errors(tmp_path: Path) -> None:
    config = json.loads(_write_config(tmp_path).read_text(encoding="utf-8"))
    with pytest.raises(ConfigError, match="不存在"):
        resolve_server(config, "missing")
    with pytest.raises(ConfigError, match="必须"):
        resolve_server(config, "")


def test_load_team_mapping(tmp_path: Path) -> None:
    path = tmp_path / "team.json"
    path.write_text(
        json.dumps({"张三": "zs", "DFTableStructure": "Domain,User"}),
        encoding="utf-8",
    )
    assert load_team_mapping(path) == {"张三": "zs"}


def test_load_team_mapping_accepts_gbk_json(tmp_path: Path) -> None:
    path = tmp_path / "team_gbk.json"
    path.write_bytes(
        json.dumps({"张三": "zs"}, ensure_ascii=False).encode("gbk")
    )
    assert load_team_mapping(path) == {"张三": "zs"}
