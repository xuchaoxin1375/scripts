[toc]



## abstract

在当前的批量建站方案下,建站人员需要做的工作已经大幅减少,早期需要人工点击的操作基本全面实现了脚本化和自动化,这包括:

- 收集并统一采集人员提交的域名到**在线表格**(google表格或者金山表格,腾讯表格起步较晚,功能不是那么完善不推荐)

- 域名提交购买(这一步只能手动,或者麻烦购买人员帮忙定期看在线表格,购买后修改状态为**待部署**)

- 宝塔面板中添加对应的网站(可以通过api批量添加,无需手动添加,联通相应的伪静态都一并配置好)

- cloudflare(简称cf)中的域名设置(此环节脚本实现,无需手动,但是注意api执行可能出现失败,如果检查网站打不开,可以再次执行或排查其他问题)

  - 往cloudflare账号面板中添加刚购买的域名

    > 其实这一步不需要域名已购买,但是购买后添加方便和后续步骤连续操作,建议是购买后在执行此步骤);

    > 这个步骤结束后可以获取到激活cf域名代理保护所需要的域名服务器组合(nameservers),比如(jeremy.ns.cloudflare.com ,aitana.ns.cloudflare.com)

  - 配置域名邮箱,安全相关的开关

- 域名供应商中的域名dns修改(以spaceship为例,此环节可以通过脚本调用api实现配置),就是利用前面cf中查询到的`nameservers`组合,然后稍等几分钟(少数情况会更久),cloudflare就可以验证你对域名的所有权,从而激活cf代理保护,隐藏服务器的真实ip

部署经过累次迭代，上述流程已经收敛为一条命令。当前推荐使用 Python 主实现，它不依赖 PowerShell，并支持并发、阶段跳过、日志文件与结果 CSV。`$pys` 指仓库的 `wp/woocommerce/woo_df/pys` 目录，可在 shell 中配置该变量以简化绝对路径：

```powershell
python $pys/deploy_wpsitesonline.py --server server2 --cf-account account2 --table /path/to/table.conf
```

`deploy_wpsitesonline.py` 可从任意工作目录执行；使用模块入口 `python -m wp_site_deploy` 时需要先进入 `$pys` 目录或设置 `PYTHONPATH`。直接调用 Python 时不读取 PowerShell 会话变量 `$cf_config`、`$spaceship_config` 等，配置文件路径通过命令行参数或 `DESKTOP`、`DEPLOY_CONFIGS`、`SP_CONFIG_PATH`、`WP_TEAM_JSON` 环境变量指定，完整规则见 [wp_site_deploy/README.md](wp_site_deploy/README.md)。

PowerShell 的 `Deploy-WpSitesOnline` 当前是转发到同一个 Python 入口的薄包装，参数名不变，只暴露原命令参数；完整能力请直接使用 Python 入口：

```powershell
Deploy-WpSitesOnline -HostName server2 -CfAccount account2
```

完整参数、默认值、退出码与阶段说明见 [wp_site_deploy/README.md](wp_site_deploy/README.md)。

为了支持多服务器多 Cloudflare 账号,且为了准确添加站点到指定服务器上,需要用户指定服务器和 Cloudflare 账户。

为了支持多服务器之间的灵活选择和切换,请在相关的配置文件(cf_config 和 server_config)中填写必要的信息(账号名,密钥,api key等)。

此命令依赖于如下配置。

### 代码下载或克隆

代码无论是采集还是建站,都从仓库下载

```powershell
git clone --recursive --depth 1 --shallow-submodules https://gitee.com/xuchaoxin1375/scripts.git C:/repos/scripts
setx PsModulePath C:/repos/scripts/PS

```

直接调用 Python 入口还需要准备以下环境：

- Python 3.11 或更高版本；
- 必需依赖 `requests`；Cloudflare 配置使用 CSV 时需要 `pandas`，使用 Excel 时还需要对应的 pandas 读取引擎（如 `openpyxl`）；Spaceship 配置为 `.xlsx` 时需要 `openpyxl`；
- 本机 `ssh`、`scp` 命令可用，并已为部署服务器与反代服务器配置 SSH 公钥登录。

详情参考: [ReadMe.md(woo_df)](..\ReadMe.md) 

### 相关配置

- 小组人员拼音映射

  创建一个`spiderTeam.json`配置文件,便于将人员名字映射成拼音缩写(或者其他规则也行),例如

  ```json
  {
      "张三": "zs",
      "李四": "ls",
      "DFTableStructure": "Domain,User"
  }
  ```

  在线部署的 Python 入口默认查找位置与覆盖方式见 [wp_site_deploy/README.md](wp_site_deploy/README.md)，也可以用 `--team-json` 或 `WP_TEAM_JSON` 显式指定；人员映射文件缺失时会保留域名表中的原始人员名并输出警告。
  
  
  
- 相关api的配置(宝塔,cloudflare,spaceship提供的密钥组合)

  - 其中宝塔和spaceship的密钥填写在各自的json配置文件中(写在配置文件中的好处是便于多账号管理和切换),务必存放在本地,不要上传到可能泄露的地方

  - Cloudflare 账号凭据写入配置文件（JSON、CSV 或 Excel），由 `deploy_wpsitesonline.py` 通过 `--cf-config` 或默认配置发现顺序读取；`wp_site_deploy` 的 Cloudflare 阶段不读取 `CF_API_EMAIL`、`CF_API_KEY` 等环境变量。仓库内其它 Cloudflare 工具可能支持环境变量，使用时以对应文档为准。

- 域名表(默认位置为桌面的`table.conf`文件中),最少3列,最多4列,分别是[域名/url,域名申请人,模板代号,网站标题)

  ```conf
  https://www.domain1.com	张三	7.es	Descubre libros que ....undo
  https://www.domain2.com	李四	2.us	
  ```

  其中网站标题是可选的,如果有,则在本地批量部署的时候会将其设置为站点标题,例如上述例子配置了2个站,第一个站域名是`domain1.com`,人员是'张三',将使用`7.es`这个模板,站点标题为`Descubre libros que ....undo`

  在线部署的 `deploy_wpsitesonline.py` 使用第一列域名和第二列人员，第三列模板代号不参与在线部署；最后一列若包含 IP 则写入 `routes.map`，否则回退到反代 IP。Python 入口的域名表与配置解析细节见 [wp_site_deploy/README.md](wp_site_deploy/README.md)。

## 在 Cloudflare 账号中添加域名并激活

如果要把一批域名加入指定 Cloudflare 账号，并继续取回 CF 分配的 NS、在注册商侧改 NS、等待激活，完整流程见 [ReadMe@CF账号添加域名@获取NS与激活.md](ReadMe@CF账号添加域名@获取NS与激活.md)。

仅建 zone 的最小命令：

```powershell
Set-CFCredentials -CfConfig $cf_config -Account account1
Add-CFZoneDNSRecords -Domains /path/to/domains.conf
```

激活还需要取 NS、在注册商改 NS 并等待 CF 状态变为 `active`；这些步骤、状态含义与失败处理都在专文中。批量或重复执行使用 `cf_batch_activate.py` 或 PowerShell 入口 `Invoke-CFBatchActivate`：默认真实写入，`--what-if`/`-WhatIf` 只预览，用法见专文第七节。

## FAQ

在环境配置正确,并且执行命令`Deploy-WpSitesOnline`或直接运行 `python $pys/deploy_wpsitesonline.py` 顺利的理想情况下,公网(https)链接马上就能访问网站了(无论网站是不是已经有上传的网站还是默认的'站点创建成功'提示,都标明此环节部署成功)

但是cloudflare的证书生效有延迟(ssl加密模式目前脚本默认设置为**灵活**,如果不是(默认可能是**完全**),会要求你自己部署证书,否则访问网站的时候会**404**或其他错误,比如500系列的服务器错误);

- 如果浏览器访问网站时提示ssl相关错误,则一般等待几分钟到半天不等,证书激活后就可以访问(解决:等待就行,部分怎么等都不行的可以换个账号手动配置)
- 但是如果cloudflare配置不完整(脚本调用api执行过程中有异常),则可能导致访问错误提示404/520..这类错误(解决:手动运行命令行`Add-CFZoneConfig`,触发从新配置cloudflare,然后重新访问)

