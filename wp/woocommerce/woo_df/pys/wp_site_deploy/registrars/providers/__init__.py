"""域名商适配器实现。

每个 ``<name>.py`` 模块按 ``registrars/registry.py`` 约定导出：
- ``PROVIDER_NAME``（可选，默认取模块名）；
- ``create_provider(config_path, account) -> RegistrarProvider``；
- ``default_config_candidates() -> Sequence[Path]``（可选，用于自动发现）。
"""
