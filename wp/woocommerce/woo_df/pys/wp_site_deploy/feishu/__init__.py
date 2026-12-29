"""飞书在线表格待部署队列来源。

- ``config``：本地飞书配置 CSV（凭据、默认目标表与列名）的发现与读取；
- ``client``：飞书开放平台最小客户端（电子表格读取与回写、知识库节点解析）；
- ``source``：链接解析、状态筛选、快照与 manifest 生成；
- ``writeback``：部署结果分类、回写前重定位与状态回写。
"""

from __future__ import annotations
