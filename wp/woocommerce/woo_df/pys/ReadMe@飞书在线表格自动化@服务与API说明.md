[toc]

## 飞书在线表格自动化：服务区分、接口与权限

本文面向需要用脚本读取或维护飞书在线表格的读者，说明飞书云文档体系中与“表格”相关的服务、常用服务端 API(Application Programming Interface，应用程序编程接口)、凭证与权限模型，以及读取表格最新版本的推荐流程。文中接口路径、权限名与限制来自 2026-12-28 核对的[飞书开放平台官方文档](https://open.feishu.cn/document/)与一次自建应用实测；接口版本、配额与控制台路径可能调整，实际执行前以[飞书开放平台官方文档](https://open.feishu.cn/document/)和[飞书开放平台开发者后台](https://open.feishu.cn/app)为准。

相关文档：

- [统一建站表适配与工作流设计](Readme@统一建站表适配与工作流设计.md)：本仓库建站主表的字段、解析与导出约定；飞书表格来源沿用该文的字段模型与校验边界。
- [飞书表格待部署队列接入设计](wp_site_deploy/DESIGN.feishu-table-source.md)：把飞书在线表格作为待部署队列的拉取、快照、完整部署集成与结果回写设计及实现边界。
- [wp_site_deploy 部署说明](wp_site_deploy/README.md)：`wp_site_feishu.py` 的 `pull`、`writeback`、`run`、`config` 命令、本地配置、快照目录与回写规则。

## 结论摘要

- 飞书没有一个统一命名为“在线表格”的单一服务；日常说的在线表格通常指 **电子表格**(Feishu Sheets)，而 **多维表格**(Bitable，产品内也称 Base)是另一套基于数据表、字段、记录和视图的业务管理服务，两者的链接(URL，Uniform Resource Locator，统一资源定位符)、token 与 API 均不同。
- 电子表格的关键标识是 `spreadsheet_token`、`sheetId` 与范围 `range`；多维表格的关键标识是 `app_token`、`table_id` 与 `record_id`；知识库链接里的 `node_token` 只是节点标识，必须先通过知识库接口换成真实文档的 `obj_token` 才能调用对应资源 API。
- 读取“最新内容”流程是：用 `tenant_access_token` 调用电子表格元数据接口取得 `revision` 与子表列表，再调用区域读取接口取得当前单元格内容；需要判断是否有更新时，定时比较元数据中的 `revision` 即可。云空间另有一套“文档版本”管理接口，用于查看、创建和删除在线文档与电子表格的归档版本，和单元格读取及 `revision` 修订号不是同一个概念。
- 权限问题分为两层：**应用权限**(API scope)决定应用能否调用某类接口，缺失时通常返回 `99991672`；**文档权限**决定当前身份能否访问具体表格，缺失时通常返回 `1310213` 或知识库 `131006`。两层都满足后接口才会成功。
- 使用 `tenant_access_token` 时，控制台里要开通“应用身份”的权限，而不是只看“用户身份”的权限；本次实测中只在“用户身份”页签开通后调用仍报 `99991672`，补开“应用身份”后立即成功。
- 自动回写状态与结果摘要需要应用身份的 `sheets:spreadsheet` 等编辑类 scope，并需要在目标表格/知识库节点授予应用编辑权限；当前只读 scope 仅够读取。本仓库的 `wp_site_feishu.py` 已按本文接口实现待部署队列拉取与回写，命令与边界见 [wp_site_deploy 部署说明](wp_site_deploy/README.md) 与 [接入设计](wp_site_deploy/DESIGN.feishu-table-source.md)。
- 导出的表格内容可能包含真实域名、服务器 IP、客户数据或账号信息，应保存在仓库外，不要提交到版本库；示例与脚本中只使用占位符或正式文档示例值。

## 在线表格类服务区分

### 服务对照

下表列出各服务的常见链接格式；表中 URL 含 `<...>` 占位符，属于不能直接打开的格式示例，实际使用时替换为真实 token。

| 服务 | 常见链接形式 | 核心标识 | 适合处理的内容 | 对应 API 系列 |
| --- | --- | --- | --- | --- |
| 电子表格(Sheets) | `https://sample.feishu.cn/sheets/<spreadsheet_token>?sheet=<sheetId>` | `spreadsheet_token`、`sheetId`、`range` | 多工作表网格、公式、单元格区域数据读写与导入导出 | `sheets/v3`、`sheets/v2` |
| 多维表格(Base/Bitable) | `https://sample.feishu.cn/base/<app_token>?table=<table_id>&view=<view_id>` | `app_token`、`table_id`、`record_id`、`field_id` | 结构化记录、字段类型、视图、筛选、表单、自动化业务数据 | `bitable/v1` |
| 知识库(Wiki) | `https://sample.feishu.cn/wiki/<node_token>?sheet=<sheetId>` | `space_id`、`node_token`，解析后得到 `obj_type` 与 `obj_token` | 把文档、电子表格、多维表格等组织成带层级的知识空间 | `wiki/v2`，内容仍用底层资源 API |
| 在线文档(Docx) | `https://sample.feishu.cn/docx/<document_id>` | `document_id`、`block_id` | 富文本、段落、标题、列表、嵌入内容等文档结构 | `docx/v1` |
| 云空间(Drive) | 文件夹与文件链接，文件在“我的空间”或共享空间中 | `folder_token`、`file_token`，文件类型区分 `sheet`、`bitable`、`docx`、`file` 等 | 文件夹目录、文件元数据、权限协作者、素材上传下载、导入导出任务 | `drive/v1` |

### 核心对象与标识

电子表格的数据模型分为表格、工作表和范围三层：

- **电子表格**(spreadsheet)：一个工作簿，唯一标识是 `spreadsheet_token`；接口返回中还会带有文档标题、版本号与拥有者等信息。
- **工作表**(sheet)：工作簿中的单个子表，唯一标识是 `sheetId`，可通过表格 URL 的 `?sheet=<sheetId>` 或接口取得；子表有标题、索引、行列数、冻结行列、合并单元格等元数据。
- **范围**(range)：读写数据时的区域表达式，格式为 `<sheetId>!<开始单元格>:<结束单元格>`，例如 `abc123!A1:U803`；也支持列范围或只写 `<sheetId>` 读取整表，具体写法与限制见[电子表格概述](https://open.feishu.cn/document/server-docs/docs/sheets-v3/overview)。

多维表格的数据模型分为应用、数据表、字段、记录和视图：

- **多维表格应用**(Base app)：一个多维表格文件，唯一标识是 `app_token`。
- **数据表**(table)：应用内的一张表，唯一标识是 `table_id`。
- **字段与记录**(field / record)：字段定义列类型与选项，记录是表中的一行，唯一标识是 `record_id`；读写记录时通常以字段名映射到值对象。
- **视图**(view)：对同一数据表的展示或筛选配置，唯一标识是 `view_id`；列表接口可带视图参数按视图筛选记录，但数据本身仍归属于数据表。

知识库与云空间提供的是容器和寻址层：

- 知识库 URL 中的 token 是 `node_token`，不是电子表格或多维表格的实际 token；调用 `wiki/v2/spaces/get_node` 后取 `node.obj_type` 与 `node.obj_token`，再按类型调用电子表格、多维表格或文档 API。
- 云空间负责文件目录、协作者权限、评论、素材与导入导出任务；电子表格、多维表格、在线文档都是云空间中的文件类型。

### 常见混淆点

- `/sheets/` 链接可直接取路径段作为 `spreadsheet_token`；`/wiki/` 链接不能直接把路径段当 `spreadsheet_token`，必须先调用知识库节点接口解析。
- URL 里的 `?sheet=<sheetId>` 是子表 ID，不是电子表格 token；构造范围时是 `<sheetId>!A1:B2`，不是 `<spreadsheet_token>!A1:B2`。
- 多维表格不是电子表格的子类型：不能用 `sheets/v2/.../values` 读取多维表格，必须使用 `bitable/v1` 的列出记录或查询记录接口。
- 上传到云空间的 `.xlsx` 文件属于文件类型 `file`，不是在线电子表格 `sheet`；要操作其单元格，需要先通过导入接口转换为电子表格，或下载文件后在本地处理。
- 知识库节点可能是快捷方式(`node_type=shortcut`)，但节点信息返回的 `obj_type` 与 `obj_token` 仍指向实际文档；使用这两个字段即可，不要拿 `node_token` 直接拼资源接口。
- 飞书电子表格 API 同时存在 `sheets/v3` 与 `sheets/v2` 路径：当前文档中表格与工作表级管理在 v3，单元格区域数据读写仍在 v2 路径下；两套接口共用同一套 `spreadsheet_token`、文档权限和大部分权限 scope。

## 鉴权与权限模型

### 常用直达入口

创建应用、获取凭据和开通权限都从[飞书开放平台开发者后台](https://open.feishu.cn/app)进入；下表汇总对应页面、导航路径和官方说明，操作时可直接点击。

| 动作 | 入口与导航路径 | 官方说明 |
| --- | --- | --- |
| 创建企业自建应用 | [飞书开放平台开发者后台](https://open.feishu.cn/app) → 创建企业自建应用 | [开发企业自建应用](https://open.feishu.cn/document/uQjL04CN/ukzM04SOzQjL5MDN?lang=zh-CN) |
| 查看或复制 App ID、App Secret | [飞书开放平台开发者后台](https://open.feishu.cn/app) → 选择应用 → 基础信息 > 凭证与基础信息 | [如何获取应用的 App ID](https://open.feishu.cn/document/faq/trouble-shooting/how-to-obtain-app-id?lang=zh-CN)；[获取访问凭证](https://open.feishu.cn/document/server-docs/api-call-guide/calling-process/get-access-token?lang=zh-CN) |
| 申请 API scope | [飞书开放平台开发者后台](https://open.feishu.cn/app) → 选择应用 → 开发配置 > 权限管理；接口报 `99991672` 时优先使用返回体 `error.helps.url` 的直达地址 | [如何为应用申请所需权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-fix-the-99991672-error)；[服务端 API 权限](https://open.feishu.cn/document/home/introduction-to-scope-and-authorization/permission?lang=zh-CN)；[权限列表](https://open.feishu.cn/document/ukTMukTMukTM/uYTM5UjL2ETO14iNxkTN/scope-list) |
| 手工构造应用权限页直达地址 | 将 `<app_id>` 与 `<scope>` 替换为实际值：`https://open.feishu.cn/app/<app_id>/auth?q=<scope>&op_from=openapi` | 格式来自[如何为应用申请所需权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-fix-the-99991672-error) |
| 创建版本并发布使权限生效 | [飞书开放平台开发者后台](https://open.feishu.cn/app) → 选择应用 → 应用发布 > 版本管理与发布 | [发布与审核自建应用](https://open.feishu.cn/document/best-practices/intro-to-custom-app-review?lang=zh-CN)；[如何为应用申请所需权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-fix-the-99991672-error) |
| 给应用授予云文档或知识库权限 | 文档网页右上角“...” → “...更多” → “添加文档应用”；知识库节点由管理员添加应用为空间成员或节点协作者 | [如何为应用开通云文档相关资源的权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-add-permissions-to-app) |

### 访问凭证

飞书开放平台使用访问凭证(Access Token)在请求头 `Authorization: Bearer <access_token>` 中鉴权。云文档类自动化最常用的是两种：

- **应用身份的 `tenant_access_token`**：以应用自身身份调用，适合后台任务和无人值守脚本。自建应用用 App ID(应用唯一标识)与 App Secret 调用 `POST /open-apis/auth/v3/tenant_access_token/internal` 获取，响应包含 `tenant_access_token` 与过期时间(本次实测字段为 `expire`，值 7200 秒)；官方文档说明有效期最长约 2 小时，应在服务端缓存并在临近过期时刷新，不要硬编码固定有效期；请求体与返回字段见[自建应用获取 tenant_access_token](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal)。
- **用户身份的 `user_access_token`**：以登录用户身份调用，能读写的数据范围与该用户本人一致，适合代替用户操作其个人云文档。获取需要 OAuth(Open Authorization，开放授权)授权码流程，需在开发者后台配置重定向地址；该流程需要浏览器交互与用户授权，本文不展开。

App ID 与 App Secret 属于应用凭据，不要写入仓库、脚本常量或日志；建议通过仓库外的本地凭据文件注入，或使用环境变量。本仓库 `wp_site_feishu.py` 默认读取本地未提交的 `deploy_configs/feishu_config.csv`（模板见 [feishu_config.csv](../../../../Config/deploy_configs_templates/feishu_config.csv)，含应用凭据、API 基址、默认目标表与回写列名；可用 `--feishu-config` 或 `FEISHU_CONFIG_PATH` 指定路径，`--no-feishu-config` 禁用）；环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 优先于配置文件中的凭据。请求示例中的 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 均为环境变量名。App ID 与 App Secret 的获取位置见[常用直达入口](#常用直达入口)。

### 接口申请与文档授权

| 权限层 | 决定什么 | 不满足时的典型表现 | 处理方式 |
| --- | --- | --- | --- |
| 应用权限(API scope) | 应用是否有资格调用某类开放接口 | 接口返回错误码 `99991672`，消息为 `No permission` 或权限不足 | 到开发者后台“开发配置 > 权限管理”开通对应 scope，按需创建版本并发布、等待管理员审核 |
| 文档权限(资源授权) | 当前调用身份是否能访问这张具体文档或知识库节点 | 电子表格返回 `1310213 Permission Fail`；知识库返回 `131006 permission denied` | 把应用添加为文档协作者或知识库成员；使用用户身份时由文档所有者通过分享授予用户权限 |

使用 `tenant_access_token` 访问非应用自有的用户文档时，除了开通 API scope，还要为目标文档授权：云文档网页右上角「...」→「...更多」→「添加文档应用」，选择目标应用并赋予阅读或编辑权限；知识库节点可由知识库管理员把应用添加为知识空间成员/管理员，或添加为节点协作者（完整步骤与权限边界见[如何为应用开通云文档相关资源的权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-add-permissions-to-app)）。添加文档应用前，目标应用需要至少开通一个[云文档 API 权限](https://open.feishu.cn/document/ukTMukTMukTM/uYTM5UjL2ETO14iNxkTN/scope-list)，且发布版本的可用范围需要包含文档所有者，否则文档应用搜索框里可能找不到该应用。本次实测的表格挂在知识库下，应用解析节点成功且 scope 开通后可直接读取；是否还需要单独添加文档应用，取决于知识库空间与节点的既有权限。

### 常用权限 scope

以下为主要读取场景的最小权限示例；同一接口往往支持多个“满足任一即可”的 scope，完整列表见[权限列表](https://open.feishu.cn/document/ukTMukTMukTM/uYTM5UjL2ETO14iNxkTN/scope-list)与[服务端 API 权限](https://open.feishu.cn/document/home/introduction-to-scope-and-authorization/permission?lang=zh-CN)，单个接口的权限要求以其[官方 API 文档](https://open.feishu.cn/document/)为准：

| 场景 | 推荐只读 scope | 读写或管理 scope | 说明 |
| --- | --- | --- | --- |
| 读取电子表格元数据与区域数据 | `sheets:spreadsheet:readonly` | `sheets:spreadsheet` | 同时接受 `drive:drive:readonly` 或 `drive:drive` 等替代 scope；写入需要编辑类 scope |
| 解析知识库节点 | `wiki:wiki:readonly` 或 `wiki:node:read` | `wiki:wiki` | 还需该节点或知识空间的阅读权限 |
| 读取多维表格与记录 | `bitable:app:readonly` | `bitable:app` | 部分新接口还接受 `base:record:retrieve` 等细分 scope |
| 访问云空间文件、文件夹与权限 | `drive:drive:readonly` | `drive:drive` | 覆盖云空间文件清单、文件元数据、权限协作者等能力 |
| 查看或管理文档版本 | `drive:drive:version:readonly` | `drive:drive:version` | 仅支持在线文档(docx)与电子表格(sheet)的文档版本列表、创建、查询与删除 |

### 权限开通与生效注意点

1. 在[飞书开放平台开发者后台](https://open.feishu.cn/app)进入目标自建应用，打开“开发配置 > 权限管理”页面，搜索并开通所需 scope；操作步骤与报错排查见[如何为应用申请所需权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-fix-the-99991672-error)，权限体系说明见[服务端 API 权限](https://open.feishu.cn/document/home/introduction-to-scope-and-authorization/permission?lang=zh-CN)。
2. 权限弹窗通常区分“应用身份权限(tenant_access_token)”与“用户身份权限(user_access_token)”两个页签；使用应用身份调用时必须在“应用身份权限”页签下勾选并确认开通，只开用户身份不会让应用身份 token 生效。
3. 常规企业自建应用开通需审核权限后，需要前往“应用发布 > 版本管理与发布”创建版本并申请线上发布，等待企业管理员审核通过后权限才生效；发布步骤见[发布与审核自建应用](https://open.feishu.cn/document/best-practices/intro-to-custom-app-review?lang=zh-CN)。个人版(Feishu Personal Edition)实测环境中应用没有历史版本记录，控制台显示“当前修改均已发布”，开通应用身份 scope 后接口立即成功，说明个人版或免审权限的生效路径与常规企业版不同。
4. 若已开通并发布仍报 `99991672`，核对是否开在错误的身份页签、当前请求是否使用了正确应用的凭据，以及返回体中的 `error.permission_violations`、`log_id` 与排查链接；权限相关日志可用返回头中的 `X-Tt-Logid` 或 `error.log_id` 在开发者后台日志检索中查找。接口报错的 `error.helps.url` 通常已经带上当前应用 ID 与所需 scope，可直接打开对应权限页；手工构造直达地址的格式见[常用直达入口](#常用直达入口)与[如何为应用申请所需权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-fix-the-99991672-error)。
5. 如果接口返回的是文档权限类错误而不是 scope 错误，再按[如何为应用开通云文档相关资源的权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-add-permissions-to-app)把应用或用户加入文档协作者；不要把 `1310213` 误判为缺少 scope，也不要把 `99991672` 误判为文档未共享。

## 常用 API 速查

### 通用约定

- 国内版使用[飞书开放平台](https://open.feishu.cn/)的开放接口基地址 `https://open.feishu.cn/open-apis`；国际版使用 [Lark 开放平台](https://open.larksuite.com/)的开放接口基地址 `https://open.larksuite.com/open-apis`。请求域名应与租户所在区域一致，示例以国内版为例；创建应用与开通权限的入口见[常用直达入口](#常用直达入口)。
- 响应通常为 JSON(JavaScript Object Notation，JavaScript 对象表示法) 结构 `{"code": 0, "msg": "success", "data": {...}}`；`code` 为 `0` 表示成功，非 `0` 时按 `msg`、错误码与排查链接处理。HTTP(Hypertext Transfer Protocol，超文本传输协议) 状态码与业务错误码要同时检查。
- 路径中的 `{spreadsheet_token}`、`{sheet_id}`、`{app_token}` 等为占位符，使用时要进行 URL 编码；查询参数 `range`、`ranges` 中的 `!`、`:` 建议编码后传入。
- 各接口有频率限制与单次数据大小限制，批量读取或写入前先查看对应接口文档的“使用限制”和“接口频率限制”；遇到 429 遵守响应给出的等待时间，不并发重试绕过。

### 鉴权与知识库

| 用途 | 方法与路径 | 关键参数与返回 |
| --- | --- | --- |
| 自建应用获取应用身份凭证 | `POST /auth/v3/tenant_access_token/internal` | 请求体 `app_id`、`app_secret`；返回 `tenant_access_token`、`expire` |
| 获取知识空间节点信息 | `GET /wiki/v2/spaces/get_node` | 查询参数 `token`；用 wiki token 查询时不传 `obj_type`，用实际文档 token 查询时传对应类型；返回 `data.node.obj_type`、`obj_token`、`title` |
| 获取知识空间子节点列表 | `GET /wiki/v2/spaces/{space_id}/nodes` | 查询参数 `parent_node_token`、`page_token`、`page_size`；返回子节点列表与分页信息 |

### 电子表格 Sheets

| 用途 | 方法与路径 | 关键参数与返回 |
| --- | --- | --- |
| 获取电子表格基础信息 | `GET /sheets/v3/spreadsheets/{spreadsheet_token}` | 返回表格标题、拥有者、URL、token 等基础信息；该接口文档未列出 `revision` |
| 获取工作表列表 | `GET /sheets/v3/spreadsheets/{spreadsheet_token}/sheets/query` | 返回 `sheets[]`，含 `sheet_id`、`title`、`index`、`hidden`、`grid_properties` 与合并单元格信息 |
| 查询单个工作表 | `GET /sheets/v3/spreadsheets/{spreadsheet_token}/sheets/{sheet_id}` | 返回指定工作表属性 |
| 获取表格元数据与版本号 | `GET /sheets/v2/spreadsheets/{spreadsheet_token}/metainfo` | 返回 `data.properties.revision`、`title`、`sheetCount` 与 `data.sheets[]`(含 `sheetId`、`title`、`rowCount`、`columnCount`) |
| 读取单个范围 | `GET /sheets/v2/spreadsheets/{spreadsheet_token}/values/{range}` | `range=<sheetId>!A1:B2`；查询参数 `valueRenderOption`、`dateTimeRenderOption`、`user_id_type`；返回 `data.revision` 与 `data.valueRange.values` |
| 读取多个范围 | `GET /sheets/v2/spreadsheets/{spreadsheet_token}/values_batch_get` | 查询参数 `ranges` 以逗号分隔多个范围；返回各范围的 `valueRange`；单次返回上限 10 MB |
| 向单个范围写入数据 | `PUT /sheets/v2/spreadsheets/{spreadsheet_token}/values` | 请求体 `valueRange.range` 与 `valueRange.values`；写入会覆盖目标区域已有数据，需要编辑类 scope 与文档编辑权限 |
| 向多个范围写入数据 | `POST /sheets/v2/spreadsheets/{spreadsheet_token}/values_batch_update` | 请求体包含多个 `valueRange`；写入与追加类接口通常有单次行数与列数上限，操作前先备份原值与当前 `revision` |
| 追加或前置插入数据 | `POST /sheets/v2/spreadsheets/{spreadsheet_token}/values_append`、`.../values_prepend` | 用于在已有数据末尾追加或在开头插入数据，接口限制与范围语义见[电子表格概述](https://open.feishu.cn/document/server-docs/docs/sheets-v3/overview)及对应接口文档 |

### 多维表格 Base

| 用途 | 方法与路径 | 关键参数与返回 |
| --- | --- | --- |
| 列出数据表 | `GET /bitable/v1/apps/{app_token}/tables` | 查询参数 `page_size`、`page_token`；返回 `items[]` 含 `table_id`、`name`、`revision` 等 |
| 列出记录 | `GET /bitable/v1/apps/{app_token}/tables/{table_id}/records` | 查询参数 `page_size`、`page_token`、`view_id` 等；单次最多返回 500 行记录，分页读取全部记录 |
| 查询记录 | `POST /bitable/v1/apps/{app_token}/tables/{table_id}/records/search` | 按条件筛选与排序记录，支持分页；权限可用 `base:record:retrieve`、`bitable:app` 或 `bitable:app:readonly` |
| 新增或更新记录 | `POST /bitable/v1/apps/{app_token}/tables/{table_id}/records`、`PUT .../records/{record_id}` | 请求体 `fields` 以字段名映射值；字段类型决定值结构(文本、数字、日期、人员、链接等) |
| 批量增改删记录 | `POST .../records/batch_create`、`POST .../records/batch_update`、`POST .../records/batch_delete` | 适合批量写入；多维表格开启高级权限时，需要为应用授予可管理权限才能操作 |

### 云空间与在线文档

| 用途 | 方法与路径 | 关键参数与返回 |
| --- | --- | --- |
| 获取文件夹下文件清单 | `GET /drive/v1/files` | 查询参数 `folder_token`、`page_size`、`page_token`；返回 `files[]` 与分页标记，文件类型含 `sheet`、`bitable`、`docx`、`file` 等 |
| 获取我的空间根文件夹元数据 | `GET /drive/explorer/v2/root_folder/meta` | 获取应用或用户云空间根目录的 token，用于列出应用自有文件 |
| 增加协作者权限 | `POST /drive/v1/permissions/{token}/members` | 查询参数 `type`(如 `sheet`)；请求体包含 `member_type`、`member_id`、`perm`；调用身份需具备添加协作者权限 |
| 获取文档版本列表 | `GET /drive/v1/files/{file_token}/versions` | 查询参数包含分页与类型信息；返回文档版本列表；权限可用 `drive:drive:version:readonly` 或 `drive:drive:version` |
| 创建、获取或删除文档版本 | `POST /drive/v1/files/{file_token}/versions`、`GET`/`DELETE .../versions/{version_id}` | 支持 `obj_type` 为 `docx` 或 `sheet`；创建为异步接口；删除后的版本进入版本回收站，默认 30 天后彻底删除 |
| 获取在线文档信息 | `GET /docx/v1/documents/{document_id}` | 返回文档元信息；文档正文通过块接口读取 |
| 获取文档所有块 | `GET /docx/v1/documents/{document_id}/blocks` | 分页返回文档块结构，适合提取富文本内容；不是电子表格单元格数据接口 |

## 读取在线表格最新内容

### 流程

```mermaid
flowchart LR
    A["表格链接<br>sheets 或 wiki"] --> B["解析标识<br>get_node 换 obj_token"]
    B --> C["获取凭证<br>tenant_access_token"]
    C --> D["读取元数据<br>revision 与 sheetId"]
    D --> E["读取单元格<br>values 最新内容"]
```

流程的核心是先把任意形式的链接归一化为一对标识：`spreadsheet_token` 与 `sheetId`，再以应用身份读取元数据和单元格。若链接直接是 `/sheets/<spreadsheet_token>`，可跳过知识库节点解析；若链接是 `/wiki/<node_token>`，必须先调用知识库节点接口确认 `obj_type` 为 `sheet` 并取得 `obj_token`；`?sheet=<sheetId>` 只用于指定子表，不参与 token 解析。

### 步骤说明

1. 准备应用凭据：在[飞书开放平台开发者后台](https://open.feishu.cn/app)选择应用，在“基础信息 > 凭证与基础信息”获取 App ID 与 App Secret（步骤见[如何获取应用的 App ID](https://open.feishu.cn/document/faq/trouble-shooting/how-to-obtain-app-id?lang=zh-CN)），填入仓库外的本地配置文件（本仓库 `wp_site_feishu.py` 使用 `deploy_configs/feishu_config.csv`）或环境变量 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`，不要在命令行历史、仓库文件或日志中硬编码凭据。
2. 获取 `tenant_access_token`：调用 `POST /open-apis/auth/v3/tenant_access_token/internal`（见[自建应用获取 tenant_access_token](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal)），检查 `code` 为 `0`，保存 token 与过期时间；后续请求统一带 `Authorization: Bearer <access_token>`。
3. 解析链接：`/sheets/` 链接直接取 `/sheets/` 后的路径段作为 `spreadsheet_token`；`/wiki/` 链接调用 `GET /open-apis/wiki/v2/spaces/get_node?token=<node_token>`（见[获取知识空间节点信息](https://open.feishu.cn/document/server-docs/docs/wiki-v2/space-node/get_node)），取 `data.node.obj_type` 与 `data.node.obj_token`；如果 `obj_type` 不是 `sheet`，说明该节点不是电子表格，应改用对应的多维表格、文档或文件 API。
4. 读取表格元数据：调用 `GET /open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/metainfo`（见[获取表格元数据](https://open.feishu.cn/document/server-docs/historic-version/docs/sheets/obtain-spreadsheet-metadata)），保存 `data.properties.revision`、`data.properties.title` 与 `data.sheets[]`；URL 中带 `?sheet=<sheetId>` 时按 `sheetId` 匹配目标子表，否则可按标题选择或处理全部子表。
5. 读取目标子表内容：按子表行列数构造范围 `<sheetId>!A1:<末列><行数>`(整表也可使用 `<sheetId>`)，将范围 URL 编码后调用 `GET /open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values/{range}`（见[读取单个范围](https://open.feishu.cn/document/server-docs/docs/sheets-v3/data-operation/reading-a-single-range)），或使用 `values_batch_get`（见[读取多个范围](https://open.feishu.cn/document/server-docs/docs/sheets-v3/data-operation/reading-multiple-ranges)）一次读取多个范围；响应中的 `data.revision` 与元数据中的 `revision` 可用于核对读取时的版本。
6. 处理与落盘：把单元格数组转换为普通字符串或表格文件；导出文件放在仓库外的专用目录，文件名带数据源与运行标识；不要把包含真实业务数据的 JSON 或 CSV(Comma-Separated Values，逗号分隔值) 文件提交到仓库。

### 版本号与最新内容

- `metainfo` 返回的 `data.properties.revision` 是表格的修订号，可用于判断是否有更新：定时读取元数据并比较 `revision`，变化后再拉取单元格内容，比每次都拉取全表更轻量。读取接口返回的 `revision` 与元数据一致时，可作为本次读取对应的版本锚点。
- `revision` 是随编辑递增的修订号，适合作为“是否有更新”的锚点，不是可回滚的命名快照。云空间另有面向在线文档与电子表格的[文档版本概述](https://open.feishu.cn/document/server-docs/docs/drive-v1/file-version/overview)接口，可列出、创建、查询和删除归档版本（列表接口见[获取文档版本列表](https://open.feishu.cn/document/server-docs/docs/drive-v1/file-version/list)），使用 `drive:drive:version:readonly` 或 `drive:drive:version` 权限；它管理的是依附于文件的版本元数据，不等同于表格单元格数据，也不能通过 `values` 接口按版本号读取。若仅需最新内容，用 `metainfo` 加 `values` 读取即可；若需要版本快照或恢复能力，应单独立项核对文档版本接口与客户端历史版本功能。
- 单次读取返回数据上限为 10 MB；大表需要按行分块或按子表拆分读取，范围过大时先检查 `rowCount` 与 `columnCount`，并控制单次请求返回体积。
- 查询参数 `valueRenderOption` 控制返回格式：缺省时不计算公式、返回公式本身；`FormattedValue` 会计算公式并返回格式化后的显示值；`UnformattedValue` 会计算但不格式化；`ToString` 返回纯文本；`Formula` 返回公式本身。读取可读内容通常使用 `FormattedValue`，并配合 `dateTimeRenderOption=FormattedString` 让日期时间以可读字符串返回。
- 单元格值不一定是纯字符串：普通文本、数字、布尔值与空值之外，超链接、提及等富文本可能返回对象或数组，例如 URL 单元格可能返回包含 `type`、`text`、`link` 的对象数组；导出 CSV 或比较内容时要递归提取文本，不能直接对数组调用字符串拼接。

### 最小可运行示例

以下 Python 示例使用环境变量读取凭据与表格链接，自动兼容 `/sheets/` 与 `/wiki/` 链接，读取链接指定的子表(未指定时取第一个子表)并打印表头与前几行。示例需要安装 `requests`，仅用于演示调用链路，实际脚本应补充错误处理、重试边界与导出逻辑。

```python
import os
from urllib.parse import parse_qs, quote, urlparse

import requests

BASE = "https://open.feishu.cn/open-apis"


def get_tenant_token():
    resp = requests.post(
        f"{BASE}/auth/v3/tenant_access_token/internal",
        json={
            "app_id": os.environ["FEISHU_APP_ID"],
            "app_secret": os.environ["FEISHU_APP_SECRET"],
        },
        timeout=15,
    )
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(data)
    return data["tenant_access_token"]


def api_get(session, path, params=None):
    resp = session.get(f"{BASE}{path}", params=params, timeout=30)
    data = resp.json()
    if data.get("code") != 0:
        raise RuntimeError(data)
    return data["data"]


def resolve_sheet_url(session, url):
    parsed = urlparse(url)
    parts = [part for part in parsed.path.split("/") if part]
    if "wiki" in parts:
        node_token = parts[parts.index("wiki") + 1]
        node = api_get(session, "/wiki/v2/spaces/get_node", {"token": node_token})["node"]
        if node["obj_type"] != "sheet":
            raise ValueError(f"wiki 节点类型为 {node['obj_type']}，不是电子表格")
        spreadsheet_token = node["obj_token"]
    elif "sheets" in parts:
        spreadsheet_token = parts[parts.index("sheets") + 1]
    else:
        raise ValueError("无法从链接识别 sheets 或 wiki 路径")
    sheet_id = parse_qs(parsed.query).get("sheet", [None])[0]
    return spreadsheet_token, sheet_id


def col_letter(n):
    letters = ""
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def cell_text(cell):
    if cell is None:
        return ""
    if isinstance(cell, list):
        return "".join(cell_text(item) for item in cell)
    if isinstance(cell, dict):
        return str(cell.get("text") or cell.get("link") or cell)
    return str(cell)


def main():
    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {get_tenant_token()}"
    spreadsheet_token, wanted_sheet_id = resolve_sheet_url(session, os.environ["FEISHU_SHEET_URL"])
    meta = api_get(session, f"/sheets/v2/spreadsheets/{spreadsheet_token}/metainfo")
    sheets = meta["sheets"]
    sheet = next((item for item in sheets if item["sheetId"] == wanted_sheet_id), sheets[0])
    range_ref = f"{sheet['sheetId']}!A1:{col_letter(sheet['columnCount'])}{sheet['rowCount']}"
    data = api_get(
        session,
        f"/sheets/v2/spreadsheets/{spreadsheet_token}/values/{quote(range_ref, safe='')}",
        {
            "valueRenderOption": "FormattedValue",
            "dateTimeRenderOption": "FormattedString",
        },
    )
    rows = [[cell_text(cell) for cell in row] for row in data["valueRange"]["values"]]
    print("title:", meta["properties"]["title"], "revision:", data["revision"])
    print("sheet:", sheet["title"], "rows:", len(rows))
    print(" | ".join(rows[0]))
    for row in rows[1:4]:
        print(" | ".join(row))


if __name__ == "__main__":
    main()
```

### 写入与修改的边界

- 写入单个范围使用 `PUT /sheets/v2/spreadsheets/{spreadsheet_token}/values`（见[向单个范围写入数据](https://open.feishu.cn/document/server-docs/docs/sheets-v3/data-operation/write-data-to-a-single-range)），请求体形如 `{"valueRange": {"range": "<sheetId>!A1:B2", "values": [[...]]}}`；目标区域已有内容会被覆盖，调用前应先读取备份原内容并记录当前 `revision`。
- 批量修改多个区域使用 `values_batch_update`；追加与前置插入使用 `values_append`、`values_prepend`。写入需要 `sheets:spreadsheet` 或 `drive:drive` 等编辑类 scope，以及该文档的编辑权限；只有只读 scope 时写入会返回权限错误。
- 面向人工维护的主表，批量写入或清空应先在本地生成变更预览，确认范围、行列数与覆盖行为后再执行；不要把自动化脚本的试运行结果直接写回生产表格。若后续接入本仓库建站主表，应先把远端表格内容导出到本地，按 [统一建站表适配与工作流设计](Readme@统一建站表适配与工作流设计.md) 校验通过后再进入部署流程。

## 常见错误与排查

| 错误码或现象 | 含义 | 排查与处理 |
| --- | --- | --- |
| `99991672` / `No permission` | 应用缺少接口所需的 API scope，或 scope 未在正确的身份类型下生效 | 对照接口文档的“权限要求”在权限管理中开通对应 scope（步骤见[如何为应用申请所需权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-fix-the-99991672-error)）；使用应用身份调用时确认开在“应用身份权限”页签；按控制台要求创建版本并发布；检查是否误用了其他应用的凭据；查看 `error.permission_violations`、`log_id` 与返回体中的 `error.helps.url` 直达链接 |
| `1310213` / `Permission Fail` | API scope 已满足，但当前应用或用户没有该电子表格的文档权限 | 使用应用身份时，在电子表格页面右上角「...」→「...更多」→「添加文档应用」添加应用并授予阅读或编辑权限；使用用户身份时，通过“分享”把用户加入协作者；完整步骤见[如何为应用开通云文档相关资源的权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-add-permissions-to-app) |
| `131006` / `permission denied` | 知识库节点或知识空间权限不足 | 将应用添加为知识空间成员/管理员，或将应用添加为节点协作者；确认节点阅读权限与 `wiki` 相关 scope 已开通；操作步骤见[如何为应用开通云文档相关资源的权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-add-permissions-to-app) |
| `1310214` / `SpreadSheet Not Found` | 电子表格 token 不存在或抄错 | 重新从链接或 `get_node` 的 `obj_token` 获取 token，确认没有把 `node_token` 当作 `spreadsheet_token` |
| `1310249` / `Spreadsheet Deleted` | 电子表格已被删除 | 在飞书客户端恢复表格或改用其他表格链接 |
| `1310251` / `Invalid Parameter` | 范围格式、子表 ID 或其他参数不合法 | 检查范围是否为 `<sheetId>!A1:B2` 形式、`!` 与 `:` 是否编码正确，确认 `sheetId` 来自当前表格的元数据 |
| `1063002` / `Permission denied` | 调用权限协作者相关接口的身份不是文档协作者或管理权限不足 | 先为应用添加文档权限或改用有管理权限的用户身份，再调用权限接口 |
| 写入无效果或返回权限错误 | 只有只读 scope，或应用仅被授予阅读权限 | 补充编辑类 scope，并把应用在文档中的权限提升为编辑；写入前确认目标范围与行数 |
| 链接解析后 `obj_type` 不是 `sheet` | wiki 节点实际是多维表格、文档或文件 | 按 `obj_type` 改用 `bitable/v1`、`docx/v1` 或云空间文件接口，不要继续调用电子表格 values 接口 |

遇到无法判断的错误时，记录完整响应中的 `code`、`msg`、`error.log_id` 与请求路径，并到[飞书开放平台开发者后台](https://open.feishu.cn/app)的“日志检索”按 Log ID 查看调用详情；不要通过反复重试掩盖权限或参数错误。

## 实测记录与边界

本次文档编写过程中，于 2026-12-28 使用飞书 Personal Edition 自建应用完成了以下只读实测，测试对象为挂在知识库下的一个电子表格，文中不保留真实应用凭据、表格 token、域名或业务数据：

- 知识库链接 `/wiki/<node_token>?sheet=<sheetId>` 经 `wiki/v2/spaces/get_node` 解析成功，返回 `obj_type=sheet` 与对应的 `obj_token`；该 `obj_token` 可直接作为电子表格 `spreadsheet_token`。
- 获取 `tenant_access_token` 返回 `code=0` 与 7200 秒过期时间；在权限管理中仅开通用户身份 `sheets:spreadsheet:readonly` 时，`metainfo` 仍返回 HTTP 400 / `99991672`；补开应用身份 `sheets:spreadsheet:readonly` 后，无需额外添加文档应用的步骤即可读取元数据与单元格，说明该环境的知识库节点权限已覆盖当前应用。
- `metainfo` 返回 `data.properties.revision` 与多个子表的 `sheetId`、标题、行列数；按 URL 中的 `?sheet=<sheetId>` 定位子表后，使用 `FormattedValue` 与 `FormattedString` 读取整表范围，返回 `data.valueRange.values` 与一致的 `revision`。
- 该表格中的超链接列返回对象数组而非纯字符串；转换为 CSV 时需要从对象中提取 `text` 或 `link`，直接字符串化会得到复杂结构。
- 2026-12-29 补充实测：在开发者后台为应用身份开通 `sheets:spreadsheet`，并在目标知识库电子表格的「添加文档应用」中把应用设为可编辑；调用 `POST /open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values_batch_update` 写回原值返回 `code=0`，核对单元格内容未变化。写入单个单元格时范围使用 `A1:A1` 这类起止相同的形式，且 `values` 必须是二维数组；`wp_site_feishu.py` 的回写实现按该形式构造请求。目标子表已将原 `老域名` 列改名为 `域名`，追加 `部署状态`、`部署结果`、`部署时间` 列，并按本地最新部署记录回填 `CF账号` 列（801 个有效域名行均有账号，1 行域名为空保持空白）；通过真实 `pull --dry-run` 读取校验（当前无待部署行），真实待部署行回写验收待有测试行后执行。
- 以下内容未在本次实测覆盖，仅依据[飞书开放平台官方文档](https://open.feishu.cn/document/)整理：多维表格记录的读写与批量接口、云空间文件清单与协作者接口、在线文档块接口、用户身份 OAuth 授权流程、跨区域国际版 Lark 端点以及云空间文档版本接口。接入这些能力前应按对应官方 API 文档核对权限、参数与限制并做最小范围验证。

## 参考文档

- [开发企业自建应用](https://open.feishu.cn/document/uQjL04CN/ukzM04SOzQjL5MDN?lang=zh-CN)：创建企业自建应用、开启权限与发布流程。
- [服务端 API 权限](https://open.feishu.cn/document/home/introduction-to-scope-and-authorization/permission?lang=zh-CN)：权限分类、最小权限原则与申请流程。
- [权限列表](https://open.feishu.cn/document/ukTMukTMukTM/uYTM5UjL2ETO14iNxkTN/scope-list)：全部服务端 API 权限(scope) 查询入口。
- [如何获取应用的 App ID](https://open.feishu.cn/document/faq/trouble-shooting/how-to-obtain-app-id?lang=zh-CN)：App ID 与 App Secret 所在页面与步骤。
- [获取访问凭证](https://open.feishu.cn/document/server-docs/api-call-guide/calling-process/get-access-token?lang=zh-CN)：`tenant_access_token` 与 `user_access_token` 的选择与获取方式。
- [发布与审核自建应用](https://open.feishu.cn/document/best-practices/intro-to-custom-app-review?lang=zh-CN)：创建版本、申请线上发布与管理员审核步骤。
- [电子表格概述](https://open.feishu.cn/document/server-docs/docs/sheets-v3/overview)：表格、工作表、范围的概念与接口方法列表。
- [获取表格元数据](https://open.feishu.cn/document/server-docs/historic-version/docs/sheets/obtain-spreadsheet-metadata)：v2 `metainfo` 接口的字段与 `revision` 说明。
- [获取工作表](https://open.feishu.cn/document/server-docs/docs/sheets-v3/spreadsheet-sheet/query)：v3 工作表列表接口与返回字段。
- [读取单个范围](https://open.feishu.cn/document/server-docs/docs/sheets-v3/data-operation/reading-a-single-range)：范围格式、`valueRenderOption` 取值与返回结构。
- [读取多个范围](https://open.feishu.cn/document/server-docs/docs/sheets-v3/data-operation/reading-multiple-ranges)：批量范围读取与 10 MB 返回限制。
- [向单个范围写入数据](https://open.feishu.cn/document/server-docs/docs/sheets-v3/data-operation/write-data-to-a-single-range)：写入接口的请求体与行为。
- [获取知识空间节点信息](https://open.feishu.cn/document/server-docs/docs/wiki-v2/space-node/get_node)：`node_token` 到 `obj_token` 的解析规则与权限说明。
- [知识库概述](https://open.feishu.cn/document/server-docs/docs/wiki-v2/wiki-overview)：知识库节点模型、权限与接口列表。
- [云文档常见问题](https://open.feishu.cn/document/server-docs/docs/faq)：应用权限与文档权限的区别、如何为应用添加文档权限。
- [如何为应用开通云文档相关资源的权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-add-permissions-to-app)：添加文档应用与知识库节点授权的操作步骤。
- [如何为应用申请所需权限](https://open.feishu.cn/document/faq/trouble-shooting/how-to-fix-the-99991672-error)：`99991672` 的排查与权限申请流程。
- [自建应用获取 tenant_access_token](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal)：应用身份凭证接口、请求体与返回字段。
- [多维表格概述](https://open.feishu.cn/document/server-docs/docs/bitable-v1/bitable-overview)：多维表格数据模型与接口方法列表。
- [列出数据表](https://open.feishu.cn/document/server-docs/docs/bitable-v1/app-table/list) 与 [列出记录](https://open.feishu.cn/document/server-docs/docs/bitable-v1/app-table-record/list)：`app_token`、`table_id` 与记录分页查询。
- [文件概述](https://open.feishu.cn/document/docs/drive-v1/file/file-overview)：云空间文件、文件 token 与 API 列表。
- [文档版本概述](https://open.feishu.cn/document/server-docs/docs/drive-v1/file-version/overview) 与 [获取文档版本列表](https://open.feishu.cn/document/server-docs/docs/drive-v1/file-version/list)：在线文档与电子表格的版本管理接口、权限与返回字段。
- [权限概述](https://open.feishu.cn/document/server-docs/docs/permission/overview)：云文档权限概念、接入流程与协作者接口。
