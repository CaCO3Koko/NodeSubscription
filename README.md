# NodeSubscription

在 GitHub Actions 的临时 Windows runner 上，从公开来源采集节点、测活，并把本轮通过测活的节点发布到自己的 Sub-Store。也可以在本机运行同一套程序。

## GitHub Actions 部署

仓库：[CaCO3Koko/NodeSubscription](https://github.com/CaCO3Koko/NodeSubscription)。工作流见 [refresh.yml](.github/workflows/refresh.yml)。

### 1. 配置 Secret

在仓库的 **Settings → Secrets and variables → Actions → Repository secrets** 新建：

| Secret | 值 |
| --- | --- |
| `NODE_SUBSCRIPTION_BACKEND_URL` | Sub-Store 后端的 HTTPS 基础地址，原发布脚本的 `--backend` 值 |

这个地址是带路径令牌的写入凭据，按密码管理：不要写入代码、Issue、日志或聊天。不要为它创建 Environment secret 后在 workflow 中填错名称。若旧令牌曾公开，先在 Sub-Store 重新生成，再更新 Secret。

工作流只需要这一个 Secret，无需提交本机的 `.env`、节点文件或 Sub-Store 配置。

### 2. 手动验证

在 **Actions → Refresh NodeSubscription → Run workflow** 选择：

- `dry-run`：在 runner 上真实采集和测活，不向 Sub-Store 发布。成功后看 Job Summary 的通过数和报告 SHA-256；这一步仍会从 GitHub 访问公开来源和节点。
- `publish`：采集、测活、发布，然后回读比对节点数量与规范化 YAML。

定时触发（`schedule`）会直接发布，不会先做一次 dry-run。首次启用定时前应先确认手动 `publish` 成功。

### 3. 定时规则

```yaml
on:
  schedule:
    - cron: '30 20 * * 1,3,5'
```

每周一、三、五 `20:30 UTC` 运行，即北京时间每周二、四、六 `04:30`（本仓库无夏令时）；相邻运行间隔依次为 2、2、3 天。GitHub cron 在工作流负载高时可能延后，不能当秒级定时器。公开仓库若连续 60 天没有仓库活动，GitHub 可能自动停用 scheduled workflow，需要到 Actions 页面重新启用；手动运行不保证永久保活。

同一时刻只跑一轮（`concurrency`，不取消正在运行的轮次）；单 job 超时 40 分钟。

### 云端每轮做什么

1. `actions/checkout` 与 `actions/setup-python` 使用提交 SHA 固定的版本，检出当前默认分支。
2. 安装 [requirements.lock.txt](requirements.lock.txt) 中固定的 Python 依赖，不使用浮动升级。
3. 运行 [fetch_upstream.py](scripts/fetch_upstream.py)，按 [upstream.lock.json](upstream.lock.json) 从官方 GitHub 地址下载固定版本的 aggregator、subs-check 和 mihomo，并核对归档及可执行文件的 SHA-256。大二进制不提交到仓库。
4. 运行 `python run.py --once --max-candidates 10000`。采集上限 300 秒、检测上限 900 秒，单节点 5 秒，并发 80；只有 `state=ready` 且至少一个通过节点才进入发布。
5. 定时运行或手动 `publish` 才执行发布：把 `verified.yaml` 整份 PATCH 到 `api/sub/Aggregator`，随后在有界重试窗口内 GET 回读，直到延迟可见的更新与本地节点数量、规范化 YAML 一致。窗口耗尽仍不一致，或没有凭据、0 节点、PATCH 失败，均返回非零并标红。
6. Job Summary 只记录状态、各阶段数量、耗时、错误码和输出 SHA-256。**不上传节点 YAML、候选、私有日志或 artifact。** runner 是临时的，结束后本地文件不保留，结果只存在于 Sub-Store。

工作流权限仅 `contents: read`，不提交、不建 PR、不发 Release。Secret 只注入发布步骤，不传给采集器和测活器。若采集/测活失败，发布步骤被跳过，远端上一版不会被覆盖。

### 云端限制

- 必须使用 `windows-latest`：跨进程运行锁依赖 Windows `msvcrt`，不能直接换成 ubuntu。固定版本是 GitHub 官方滚动标签，其 OS 镜像会更新。
- GitHub 托管 runner 的出口 IP 是共享云地址，不是校园网。目标节点或来源可能拒绝云机房 IP、限流或超时；GitHub 也可能限制自动化批量外连。通过数是当轮该出口的实测值，不保证其他网络可用。
- 托管 runner 上没有本机 My Clash/`127.0.0.1:7897`。发布和采集默认直连；不要让脚本回退到带明文凭据的代理默认值。
- 公开仓库的 Actions 日志与 Summary 对外可见，因此代码只输出统计和哈希。节点来源本身是公开免费列表，其可靠性与隐私不保证；不要把此订阅用于敏感流量或账号认证。
- 如果托管 runner 经常失败，应先看是来源抓取、节点测活还是后端发布失败，再决定停用定时或改自托管 runner；不要在本机绕过校园网限制重新开启此前的计划任务。

## 本机运行

要求 Windows x64、Python 3.12。已有 `.venv` 时可直接执行：

```powershell
.\run.ps1 -Once -MaxCandidates 10000
# 等价于 .\.venv\Scripts\python.exe run.py --once --max-candidates 10000
```

本机若缺少 `upstream/`，先准备固定版本：

```powershell
.\.venv\Scripts\python.exe scripts/fetch_upstream.py
```

普通模式采集、测活、导出后退出，不常驻 HTTP 服务。显式 `-Serve` 可启动本机订阅服务（见 `run.ps1 -?` 与 `run.py --help`）。主配置为 [config.example.json](config.example.json)，公开来源在 [config/aggregator.json](config/aggregator.json)，测活参数在 [config/subs-check.yaml](config/subs-check.yaml)。自定义配置另存为被 Git 忽略的 `config.local.json`。

### 手动发布（本机）

发布凭据不再写在代码里，必须由环境变量、命令行参数或进程内存注入：

```powershell
$env:NODE_SUBSCRIPTION_BACKEND_URL = Read-Host -MaskInput "Sub-Store backend URL"
# 可选代理，必须显式设置；不设置则直连
# $env:NODE_SUBSCRIPTION_PROXY = http://127.0.0.1:7897
.\.venv\Scripts\python.exe publish_aggregator.py --sub Aggregator
Remove-Item Env:\NODE_SUBSCRIPTION_BACKEND_URL
```

也可运行 `publish-aggregator.ps1`，同样从环境读取变量。禁止把凭据作为默认值提交。`--proxy`、`--backend` 仅用于当次进程；GitHub runner 不设代理。

## 输出与配置

每轮在本机 `output/日期时间-轮次标识/` 新建目录：

| 文件 | 用途 |
| --- | --- |
| `verified.yaml` | 本轮通过测活的节点，含节点凭据；Git 忽略，禁止上传公开仓库 |
| `candidates-unchecked.yaml` | 公网候选全集，未保证可用，同样含凭据 |
| `report.json` | 状态、各阶段计数、耗时、错误码与输出哈希；云端不上传 |

`output/latest.json` 指向最近一轮。失败不会把旧文件冒充本轮成功；历史目录保留。`runtime/`、`output/`、`.venv/`、`upstream/`、`*.private.log`、`config.local.*` 均被忽略。真实 `config/aggregator.json` 只含公开 HTTPS 来源，可提交；备份文件和带凭据的本地配置不要提交。

默认从公开来源收集基础及特殊协议，最多送检 10,000 个公网候选，超过上限时抽样并记录 `not_tested_count`。实际通过量取决于来源更新、出口和节点状态。通过只代表本轮能访问测活地址，未启用带宽测速与媒体解锁检测。

## 安装、测试与许可证

```powershell
# 仅重建本机环境需要
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.lock.txt

.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q runner.py pipeline.py owned_process.py network_guard.py protocol_credentials.py run.py tests compat scripts
```

固定上游：[wzdnzd/aggregator](https://github.com/wzdnzd/aggregator) `64717a296a5ed8538f897d4a08091c4ee8ae2c97`（Apache-2.0）、[beck-8/subs-check](https://github.com/beck-8/subs-check) `v1.6.6`（GPL-3.0）、[MetaCubeX/mihomo](https://github.com/MetaCubeX/mihomo) `v1.19.34`（GPL-3.0；仅作版本探测）。归档下载后均先核对 [upstream.lock.json](upstream.lock.json) 的校验值；上游许可证随下载归档保存在 runner 的 `upstream/`。

本仓库衔接代码尚未指定独立发布许可证；分发或再发布前请先补充明确许可证并保留上游声明。历史采集、测活与本机装载验证见 [docs/validation.md](docs/validation.md)。
