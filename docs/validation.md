# 单次采集、测活与文件导出验证（2026-12-08）

当前目标为“每次启动 → 批量采集 → 真实代理测活 → 导出本地文件 → 退出”。默认不再常驻 HTTP 服务。以下是本次修订证据；后半部分保留的 HTTP 订阅记录属于早期版本，不代表当前默认行为。

## 当前工作流

- 双击 `start.cmd` 或执行 `run.ps1`，默认单轮。`--once` 为显式别名，`--serve` 才保留持续更新服务。
- 每轮独立 `output/日期时间-标识/`：`verified.yaml` 为本轮测活通过，`candidates-unchecked.yaml` 为公网候选全集，`report.json` 为计数、耗时和路径。
- 本地文件导入不依赖采集程序继续运行。失败或取消不引用旧成功文件；晚期发布、报告落盘失败时撤回本轮 `verified.yaml`，候选和历史文件保留。删除失败会记录安全的清理异常类型。
- `output/latest.json` 区分 running / ready / failed。成功退出码为 0，失败为 1，取消为 130。跨进程锁阻止重复启动共用输入目录。

## 自动验证与修复

最后一次完整 unittest：**51 项通过，38.938 秒**；包含晚期失败测试中的六个子例。完整 compileall 退出码 0；PowerShell AST 语法错误 0。

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q runner.py pipeline.py owned_process.py network_guard.py protocol_credentials.py run.py tests compat scripts
```

新增覆盖默认单轮完成/失败/取消、服务模式失败后重试、文件在关闭全部输入服务后仍可读、1500 候选不会静默限为 300、重复进程锁、特殊协议完整暂存及哈希拒绝、真实固定转换器双次转换与凭据保留。已有网络、公网端点、解压上限与 owned 子孙进程回归保留。

固定转换器的 VLESS Reality、VLESS WS、Hysteria2 两次 URI→YAML→YAML 转换，UUID、Reality 公钥/short-id/flow/fingerprint、传输参数及密码大小写均保留。特殊协议最终 target 仍为 `clash`；`clash.meta` 不在固定上游允许目标中。

Hysteria2 上游 URI 转义密码限制通过窄兼容层处理：只在存在唯一原始 URI 和输出对应证据时解码一次，`%2B → +`、`%252B → %2B`；YAML/JSON、其它协议、混合文档、无效编码或不唯一映射不变。8 项新增回归包括固定 `AirPort.decode` / subconverter 四次真实离线转换；启动烟测确认凭据挂钩与网络 guard 同时生效。上游对明文 `hy2://` 的识别边界没有扩大，base64 包装的该别名已实际通过转换。

## 批量真实运行

均通过默认 `run.ps1`，重新抓取公开来源并在结束后退出，未用旧产物冒充本轮结果。

| 轮次 | run_id | 采集候选 | 公网送检 | 测活通过 | 总耗时 |
| --- | --- | ---: | ---: | ---: | ---: |
| 基础协议扩源 | `23a735f1764b4d0d990b5acf8e301d5c` | 4378 | 3842 | 7 | 282.92 秒 |
| 启用特殊协议及 HY2 凭据兼容 | `c51ab2ec429e4fd7b06971781aee0593` | 7175 | 4407 | 7 | 326.34 秒 |

两轮公网候选全部送检，`not_tested_count=0`。第二轮比首轮多采集特殊协议，但通过量没有增加。候选数和经过固定测活的通过数分别报告，不能把 7175 写为可用节点数。

第二轮通过结果路径为 `output/20261208-110826-c51ab2ec/verified.yaml`，SHA-256 为 `95a83661fd25729b83b8719608a5054d269f020f4600c0238f6132080064316b`。对应脱敏 `report.json` 保存在相同目录。

纯聚合协议统计保存在 `runtime/special-protocol-audit-20261208-37a4eaf693aa4b6cb5f6cfd0b756e2df/quantity-aggregate-summary.json`。第二轮通过构成为 Hysteria2 4、HTTP 1、SOCKS5 1、SS 1。检测输入与公网候选一致，日志确认加载 4407 并完成检测和保存。当前 info 日志没有逐节点失败原因，不能把其它失败节点归因为过期、超时或不支持协议；未找到确认的统一配置错误。

## 本地文件客户端验收

在主程序退出后，使用本工程独立核心副本执行：

```powershell
.\.venv\Scripts\python.exe -B scripts/file_acceptance.py --mihomo '.\upstream\mihomo-probe\mihomo.exe' --subscription '.\output\20261208-110826-c51ab2ec\verified.yaml'
```

结果 passed，7 个节点由真正的 `type: file` provider 全部载入。节点名字哈希一致，原文件与 provider 副本 SHA-256 一致，`subscription_http_used=false`。证据：`runtime/file-acceptance/599fb1c9f935467ab2c310ed79db70e8/summary.json`，耗时 2.38 秒。首轮 7 节点也已通过同类独立文件验收。

验收核心报告 v1.19.34，副本 SHA-256 为 `3252ed9449c0e904fd07452b18366b90da77e14a5696e567de11d7839d6cf4b6`；来源为本机既有文件，build info 含 modified=true，未将其标为官方发布包验证通过。配置与运行时 API 确认代理端口为 0、TUN 关闭，配置关闭 DNS、自动更新与 provider 健康检查。验收 owned 进程正常退出、controller 已关闭；没有宣称本次验收完成 OS 全监听清点或网络沙箱验证。

## 独立审查与证据边界

发布/文件语义、网络/进程/凭据边界按组交由独立 Verifier，确认发现再交干净上下文 Skeptic。三项修复有真实 RED→GREEN：默认模式重复启动造成输入串轮；`--serve` 一次失败后提前退出；晚期导出/报告失败遗留本轮成功命名文件。最后一项覆盖三个失败点 × OSError/KeyboardInterrupt 六例，并验证候选及历史字节保留。最终增量复核无剩余确认阻断。

本轮不启用带宽测速、媒体解锁；测活不保证之后仍可用。公网域名预检不等于连接锁定或 OS 沙箱。特殊协议识别仅运行项目内固定哈希核心的 `-v`，固定版本源码确认该分支在配置初始化前返回；采集 `--skip-alive-check` 也在启动代理服务前返回，regularize / locate / residential 全部关闭。

Python argparse、ThreadPoolExecutor、msvcrt 文档通过 Context7 与 Python 3.12 官方页面核对。精确 mihomo 版本启动实现及固定转换器缺陷以官方 tag 源码核对；Context7 不覆盖处保留局限。未发现可用网页搜索工具，未声称执行搜索。README 检查确认代码块和本地链接有效；仍提示根 LICENSE 未指定，本轮没有替用户选择衔接代码许可证。图片、徽章、贡献章节和目录检测属于通用建议，不为本机 CLI 填写无关内容。

两个工程均无 Git 元数据，未擅自初始化或提交。日常代理配置及运行生命周期未操作，旧 SubsCheckHub 数据未迁移或删除。

---

# 历史：早期 HTTP 订阅闭环


# 实测与交付记录

目标是“公开来源采集 → 真实代理测活 → 固定本机订阅”。独立工程为 `NodeSubscription`；旧 SubsCheckHub 保留，本次没有迁移私有数据。

## 自动验证

最终代码运行了以下命令，26 项 unittest 全部通过，compileall 退出码为 0：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q runner.py pipeline.py owned_process.py network_guard.py run.py tests compat scripts
```

夹具覆盖固定转换器真实二进制的本地转换、精确 `!<str>` 标签兼容和危险标签拒绝、采集/检测非零退出与缺文件、空结果、超时、尚未完成却已写输出、端口冲突、HTTP Host 检查、旧结果失效、gzip 解压后上限、公网端点过滤与输出复验。Windows 子孙进程 heartbeat 测试确认 owned Job 关闭后孙进程停止，无关进程继续运行。

## 首次真实外网闭环

以下两轮均重新抓取公开来源，使用固定 subs-check 检测，不复用旧文件。这里的“通过”是测活通过。

| 轮次 | run_id | 候选 / 送检 / 通过 | 总耗时 |
| --- | --- | --- | --- |
| 首轮 | `05894b09a476471c8732867e2d1ac524` | 231 / 231 / 11 | 60.77 秒 |
| 刷新轮 | `39c81323ddd1493291c0f29513e948ee` | 231 / 231 / 12 | 63.09 秒 |

独立 mihomo 核心从 `http://127.0.0.1:43127/subscription.yaml` 首次载入 11 个节点，下一轮对同址 provider 执行 PUT，返回 204，随后 GET 得到 12 个节点。两轮均比较了节点数量、排序后名字 SHA-256，以及 provider 缓存文件与 HTTP 正文的 SHA-256；全部一致。

此窗口 HTTP 正文 SHA-256 分别为：

```text
72bdc57e6ad87bacc9754515b28d604472db8067da3cf2ca110530ed423d8bec
b733ab8f7ebdcfbb5daa783867941e027a4b7a6ce3ffa98d5d060c5b87ae84f1
```

独立客户端实际报告版本 `v1.19.34`。目前锁定的探测二进制取自官方 GitHub Release `v1.19.34` 的 `mihomo-windows-amd64-v1.19.34.zip`（归档 SHA-256 `f6b855de8722781caea62686f0301f89625fc558d48c1103ffdd98dad7f7f488`），解出的 EXE SHA-256 为 `3252ed9449c0e904fd07452b18366b90da77e14a5696e567de11d7839d6cf4b6`。工作流每次下载后核对这两个哈希；探测只用 `-v`，不启动代理。

该客户端没有开启代理端口、TUN 或 DNS。实际监听检查仅发现该 owned PID 在 `127.0.0.1:12321` 监听 controller；验收结束后 owned 客户端已退出。没有停止、重启或读取日常代理配置。

可复现验收入口：在主程序连续运行至少两轮时，用独立终端执行：

```powershell
.\.venv\Scripts\python.exe scripts/client_acceptance.py --mihomo '<path-to-mihomo.exe>' --timeout 4200
```

脚本会创建全新数据目录，拒绝用原 provider 缓存证明导入成功，只保存统计和哈希到 summary.json。首次及下一轮发布必须都在超时预算内完成；日常每小时更新时可调整脚本的 `--timeout`。


## 审查修复后的最终复测

同一最终代码完成新的两轮真实采集与检测：

| 轮次 | run_id | 候选 / 公网送检 / 通过 | 总耗时 |
| --- | --- | --- | --- |
| 首轮 | `30cd62f6fe5a4298857ef4d940033171` | 231 / 221 / 11 | 59.91 秒 |
| 刷新轮 | `1e4653f27a7c46eebb10caec0cbbdd84` | 231 / 221 / 11 | 57.59 秒 |

共 10 个候选未满足公网端点检查，不进入真实检测。全新的独立客户端首次加载 11 个，下一轮同址 PUT 刷新仍为 11 个；两轮的节点名字哈希和正文哈希均发生变化，GET 内容与对应 HTTP 正文及缓存完全一致，证明读取的是本轮新结果。

```text
首轮正文 SHA-256: a4398adf0916f372b86a0382943057282d6c7c85e86d0a6a1b9c64b42918050b
刷新正文 SHA-256: 7bf8482ad8abdcdca269670eb564fe0b305cb722a36d4e1d73f332e1379f9017
```

最终客户端监听检查仅发现该 PID 的 `127.0.0.1:11068` controller；进程 executable 位于本工程新建的 client-acceptance 目录。验收结束后该 PID 已不存在。最终机器可读证据为 `runtime/client-acceptance/af130c14b87f4a8ea72dc5c67af90b2c/summary.json`，只含计数、轮次与哈希。

默认交付入口随后切回 `run.py`，按配置每轮完成一小时后自动再次更新；没有设置系统开机自启或更改日常代理配置。

## 独立审查

两组只读 Verifier 分别检查发布契约与网络/进程边界，再由干净上下文 Skeptic 逐条筛选。确认并修复了两项 P2：上游 gzip 可能在解压后超过限制；非公网候选可能借本机代理通过测活。两项均有 RED→GREEN 回归，最终完整测试全绿。

并发调用同一 Pipeline 对象时，较早轮可能覆盖较晚轮状态。当前 CLI 的唯一入口严格串行，没有并发刷新 API，因此将它记录为未来新增并发入口前必须处理的限制，没有扩大当前实现。

每轮新目录、保存成功与下一次检查时间双日志、非空合法结果构成发布门禁。固定 v1.6.6 源码确认其保存成功日志在写入成功之后，下一次检查时间在保存和后续动作返回之后；没有要求额外的 status API 才能成立。

## 使用限制与证据边界

这里只验证了当前两处公开来源和受支持协议的测活，没有验证带宽、媒体解锁、所有协议、日常 GUI 点击导入或长期连续运行。域名的公网预检不等于连接 IP 锁定或 OS 网络沙箱；Windows Job Object 约束进程所有权，不是文件或网络权限沙箱。来源请求使用固定 GitHub 主机、标准 TLS、重定向校验以及 16 MiB 传输/解压上限。

初期失败已定位为 `read(None)` 兼容、精简 pref.toml 丢失必要 section、转换器 `!<str>` 标签兼容，均已修复。失败轮次保持 HTTP 503，没有用旧输出掩盖失败。

Context7 用于 PyYAML、uv 和 mihomo 文档核对；未发现可用网页搜索工具，改为直接核对官方网页和固定 tag 源码，没有声称执行过网页搜索。当前两个工程目录均无 Git 元数据，未初始化仓库或创建提交。

官方证据：[subs-check 保存流程](https://github.com/beck-8/subs-check/blob/v1.6.6/app/app.go)、[本地保存实现](https://github.com/beck-8/subs-check/blob/v1.6.6/save/method/local.go)、[mihomo provider 配置](https://github.com/MetaCubeX/meta-docs/blob/main/docs/config/proxy-providers/index.md)、[provider API](https://github.com/MetaCubeX/mihomo/blob/v1.19.34/hub/route/provider.go)。

README 结构检查确认代码块闭合、本地链接均存在。保留了“没有根 LICENSE”的提示，因为本机衔接代码尚未指定发布许可证，文档明确链接上游原有许可证，没有编造授权。图片、徽章、贡献指南等建议不适用于当前本机 CLI 交付，未为消除提示添加内容。

默认服务首轮已再次通过：run_id `6fefacd64fdf4867912b44ce582bb771`，候选 231、送检 220、通过 11。固定地址实际 HTTP 200，返回节点数与本轮 journal 一致，HTTP 正文 SHA-256 与本轮记录一致。后续每轮使用当前公开来源重新检测，数量可能变化。

## 单次导出复测（2026-12-08）

当前默认入口已切换为单轮采集、测活、文件导出后退出。最终特殊协议轮次 `c51ab2ec429e4fd7b06971781aee0593` 采集 7,175 个候选，公网送检 4,407 个，测活通过 7 个，耗时 326.34 秒；程序自动退出，固定订阅端口没有监听，项目 owned 进程为空。通过文件为 `output/20261208-110826-c51ab2ec/verified.yaml`，候选文件为同目录 `candidates-unchecked.yaml`。

第二轮协议聚合为：转换候选 VMess 3,775、SS 546、VLESS 2,547、Trojan 176、Hysteria2 56、HTTP 41、AnyTLS 16、WireGuard 8、SOCKS5 7、TUIC 2、Hysteria 1；公网送检保留 4,407 个；通过为 Hysteria2 4、HTTP 1、SOCKS5 1、SS 1。检测器日志只提供批量加载和保存标记，没有逐节点失败原因，不能把未通过节点归因到过期、超时或协议不支持。

程序退出后使用项目独立 mihomo 副本和 file provider 验收：7 个节点全部载入，源文件与 provider 副本 SHA-256 均为 `95a83661fd25729b83b8719608a5054d269f020f4600c0238f6132080064316b`，`subscription_http_used=false`；owned 客户端退出码 0，controller 已关闭。证据为 `runtime/file-acceptance/599fb1c9f935467ab2c310ed79db70e8/summary.json`。

最后一批 8 个候选来源没有加入配置。调查时默认 DNS 对 `raw.githubusercontent.com` 超时，但现有系统代理读取 NoMoreWalls 返回 HTTP 200（77,268 字节、1.69 秒），公共 DNS `1.1.1.1` 能解析同域名。这个结果只能说明默认 DNS 路径异常，不能区分本机 DNS、默认上游或运行环境限制；安全预检保持不变。