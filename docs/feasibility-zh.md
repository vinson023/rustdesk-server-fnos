# RustDesk Server → 飞牛 fnOS FPK 应用可行性分析

- 分析对象：https://github.com/rustdesk/rustdesk-server（RustDesk Server OSS）
- 目标平台：飞牛 fnOS（x86_64 + ARM）
- 验证环境：内网测试机 192.168.1.10，fnOS 1.2.1010，Linux 6.18.18-trim，x86_64 / 16C / 8G
- 文档依据：`D:\RustDeskServer\飞牛开发文档`（官方开发者文档全量快照，fnpack 1.2.4 / 文档更新至 2026-07-31）
- 结论日期：2026-11-13

> 说明：本文档中的设备地址（如 `192.168.1.10`、`2001:db8::10`）、服务器公钥等
> 均为示例占位值，实际使用请替换为你自己的环境。

---

## 一、结论摘要

**可行，且属于低成本、低风险类型。推荐采用「Native 应用 + 官方静态二进制 + 统一网关管理页」方案，x86 与 ARM 各出一个 FPK 包。**

| 维度 | 判定 | 说明 |
|---|---|---|
| 技术可行性 | ✅ 完全可行 | 官方发布的 hbbs / hbbr 是**静态链接 PIE 可执行文件**，已在测试机上实测运行 |
| x86 支持 | ✅ 已验证 | `rustdesk-server-linux-amd64.zip`（v1.1.16）在 fnOS 1.2.1010 上启动成功，5 个端口全部正常监听 |
| ARM 支持 | ✅ 具备条件 | 官方提供 `linux-arm64v8.zip` / `linux-armv7.zip`，已校验为合法 aarch64 静态 ELF；缺真机做运行验证 |
| 打包可行性 | ✅ 已验证 | 测试机自带 `fnpack 1.2.4` + `appcenter-cli`，官方模板可生成完整骨架 |
| 权限要求 | ✅ 低 | 仅需 `run-as=package`（专用用户），**不需要 root**，不访问用户文件 |
| 主要风险 | ⚠️ 中 | ① 多端口（5 个）超出 manifest 单端口模型 ② 公网部署需用户自行端口映射 ③ AGPL-3.0 合规 |
| 预估工作量 | 3–5 人天 | 首个可安装 PoC 约 1 人天内可出（**P0 已完成**，见第十一章） |
| 附加价值 | ⭐ 高 | OSS 版**没有 Web 管理界面**，FPK 的管理页正好补上这个缺口 |

---

## 二、项目现状分析

### 2.1 项目基本情况

| 项 | 值 |
|---|---|
| 仓库 | rustdesk/rustdesk-server |
| 语言 | Rust（2025 年已由 Go 重写为 Rust） |
| 许可证 | **AGPL-3.0** |
| Star | 10.7k |
| 最新版本 | v1.1.16（2026-07-20） |
| 主分支状态 | master 活跃（2026-11-08 有提交） |
| 产物 | `hbbs`（ID/信令服务器）、`hbbr`（中继服务器）、`rustdesk-utils`（命令行工具） |

### 2.2 运行时特点（对打包极有利）

- **静态链接**：`ldd` 显示 `statically linked`，不依赖 glibc 版本，理论上可跑在任意 Linux（含 musl 系统）。这消除了「fnOS 系统库版本不匹配」这一最常见的移植障碍。
- **零运行时依赖**：不需要 Node / Python / Java / 数据库服务。内嵌 SQLite（`db_v2.sqlite3`），首次启动自动建库。
- **配置方式灵活**：命令行参数 / 环境变量 / `.env` / INI 配置文件四种方式，优先级为 参数 > `--config` > `.env` > 环境变量。
- **工作目录决定数据位置**：密钥 `id_ed25519(.pub)` 与 `db_v2.sqlite3` 都写在**进程当前工作目录**，因此只要把 cwd 设为 `${TRIM_PKGVAR}/data`，数据自然落在持久化目录，升级不丢。

### 2.3 端口占用（决定 FPK 打包方式的关键约束）

| 端口 | 协议 | 用途 | 可配置 |
|---|---|---|---|
| 21114 | TCP | RustDesk Server **Pro** 的 Web 控制台 / API（OSS 版**不使用**） | — |
| 21115 | TCP | hbbs 附加端口，NAT 类型测试 | 随 `-p` 偏移（PORT-1） |
| 21116 | TCP + **UDP** | hbbs 主端口，ID 注册/心跳、UDP 打洞 | `-p` |
| 21117 | TCP | hbbr 中继 | `-p` |
| 21118 | TCP | hbbs WebSocket（供 Web 客户端） | 随 `-p` 偏移（PORT+2） |
| 21119 | TCP | hbbr WebSocket 中继 | 随 `-p` 偏移（PORT+2） |

> 实测确认：`hbbs -p 21116` 会同时绑定 21115/21116(TCP+UDP)/21118，`hbbr -p 21117` 绑定 21117/21119。
> 即单个进程会占用**一组**端口，这是 fnOS manifest「只能声明一个 service_port」模型的直接冲突点（见 4.1）。

### 2.4 架构支持

官方 Release 提供的 Linux 资产：

| 资产 | 架构 | 说明 |
|---|---|---|
| `rustdesk-server-linux-amd64.zip` | x86_64 | ✅ 已实测 |
| `rustdesk-server-linux-arm64v8.zip` | aarch64 | ✅ 已校验 ELF 类型 |
| `rustdesk-server-linux-armv7.zip` | armhf (32-bit) | 存在，可作兜底 |
| `rustdesk-server-linux-i386.zip` | i386 | 基本无需求 |

Docker 镜像 `rustdesk/rustdesk-server` 与 `rustdesk-server-s6` 均为多架构清单：`linux/amd64`、`linux/arm64`、`linux/arm/v7`（s6 另有 386），已实测拉取运行成功（v1.1.16）。

### 2.5 功能缺口（= 我们的增值点）

- OSS 版**没有 Web 管理界面**（Web 控制台是 Pro 版付费功能）。
- 无「一键获取客户端配置」能力，用户必须自己去翻日志找 Key，手抄 ID 服务器 / 中继地址。
- 无连接自检、无设备列表、无日志查看。

→ FPK 应用的管理页可以完整覆盖这三块，把「裸二进制」变成「NAS 用户能用的应用」。

---

## 三、fnOS 侧约束梳理（依据开发文档）

### 3.1 应用包结构与打包

- `fnpack create/build`，必需项：`manifest`、`config/privilege`、`config/resource`、`ICON.PNG`、`ICON_256.PNG`、`app/`、`cmd/`、`wizard/`、`app/{desktop_uidir}/`。
- 安装后布局固定：`/var/apps/{appname}/` 下 `target`(程序) / `etc`(配置) / `var`(持久数据) / `tmp` / `home` / `shares` / `cmd` / `wizard`，均为软链到 `/vol{n}/@app*`。
- 生命周期脚本 9 个：`install_init/_callback`、`main(start|stop|status)`、`upgrade_init/_callback`、`uninstall_init/_callback`、`config_init/_callback`；退出码 `0=成功/运行中`、`1=失败`、`3=未运行`。

### 3.2 架构声明（决定「必须出两个包」）

文档明确规定：

> `platform`：`x86` 支持 x86 设备；`arm` 支持 ARM 设备；`all` 同时支持两者，**仅当应用包不包含特定架构二进制时使用**。

我们的包内含 `hbbs`/`hbbr` 原生二进制 → **不能用 `platform=all`**，必须分别构建 `platform=x86` 与 `platform=arm` 两个 FPK（同一套源码，构建脚本切换二进制与 manifest 字段）。

> 补充技巧：`platform=arm` 的包内可同时放 `arm64` 与 `armv7` 两套二进制，`cmd/main` 里按 `uname -m` 选择，兼容老 ARM 机型。

### 3.3 端口模型（最大约束）

- `manifest.service_port` **只能声明一个**端口；`checkport=true`（默认）时系统会在启动前检查该端口是否被占用。
- 文档建议：「不监听固定端口的应用可以省略 `service_port`，或设置 `checkport=false`」。

→ 我们的方案：`service_port=21116`（最具代表性的端口）+ `checkport=false`，其余 21115/21117/21118/21119 及 21116/UDP 由 `cmd/main` 自行检查并在冲突时给出可读错误（写入 `TRIM_TEMP_LOGFILE`）。

### 3.4 访问入口三种模型

| 模型 | 路径形态 | 登录态 | WebSocket | 适用 |
|---|---|---|---|---|
| 端口服务 | `http://nas:{port}` | 无关 | 支持 | 独立服务 |
| index.cgi | `/cgi/ThirdParty/{app}/index.cgi/` | 校验 | ❌ | 静态页 |
| **统一网关** | `/app/{appname}` | 校验 + 注入 Header | ✅ | **常驻服务（推荐）** |

统一网关要求：服务监听 `${TRIM_APPDEST}/{gatewaySocket}`，最低系统版本 **1.1.3100**（测试机 1.2.1010 满足），并会转发 `X-Trim-Userid` / `X-Trim-Isadmin` / `X-Trim-Username`。

→ 我们的管理页走统一网关：复用 NAS 域名 + NAS 登录态，用户不用记端口。

### 3.5 权限与资源

- `config/privilege`：`run-as=package`（专用用户）即可满足需求。RustDesk **不需要**访问用户文件、GPU、设备节点，**无需 root**，比常见的 `run-as=root` 下载器类应用更安全。
- `config/resource`：可选的 `data-share`（如 `rustdesk/backup` 用于放置密钥备份），`usr-local-linker` 可暴露 `rustdesk-utils`（一般不需要）。
- 环境变量：必须使用 `TRIM_APPDEST` / `TRIM_PKGVAR` / `TRIM_PKGETC` / `TRIM_TEMP_LOGFILE` / `TRIM_SERVICE_PORT` 等，禁止硬编码路径。

### 3.6 已有可参考实例（同一台设备，作者 your-github-name）

测试机上已装 `gopeed`(Native, platform=x86, run-as=root, 自带启停脚本)、`omnibox`/`metube`/`termix`(Docker-project)、`fndepot`(网关 `gatewaySocket: fndepot.sock` + `gatewayPrefix: /app/fndepot`)。说明本机作者已跑通 Native、Docker、网关三条路线，可直接复用其工程约定（`allUsers=false` + `control.accessPerm=readonly` + `checkport=false`）。

---

## 四、两种落地方案对比

### 方案 A：Docker 应用（docker-project + docker-compose）

- 镜像 `rustdesk/rustdesk-server` 多架构齐全，`compose` 里 `ports` 直接映射 5 个端口，`cmd/main` 只需 `docker inspect` 判状态。
- 优点：最快（2–4 小时可出包）、升级换 tag 即可、与官方镜像行为完全一致。
- 缺点：强依赖飞牛「Docker」应用；多一层网络栈（bridge 模式下 UDP 打洞、NAT 类型判断可能不如 host 模式准确，需实测）；占用磁盘更大（~13MB 镜像 + 层）；用户侧多一个「Docker 项目」概念。
- 结论：**可作为备选 / 快速验证形态**，不建议作为主线。

### 方案 B：Native 应用（官方静态二进制）✅ 推荐

- 直接把 `hbbs` / `hbbr` / `rustdesk-utils` 放进 `target/bin/`，`cmd/main` 管理两个进程。
- 优点：无 Docker 依赖；静态二进制零依赖；体积小（amd64 三件套约 13MB，压缩后 ~6MB）；可精确控制 cwd / 日志 / 端口；可用网关托管管理页；权限最小化（package 用户）。
- 缺点：需自行维护双架构构建流水线与进程守护；需自己做管理页。
- 结论：**主线方案**。

| 对比项 | A: Docker | B: Native |
|---|---|---|
| 出包速度 | ⭐⭐⭐⭐⭐ | ⭐⭐⭐ |
| 依赖 | 需 Docker 应用 | 无 |
| 网络性能/打洞 | ⭐⭐⭐（bridge，可用 host 弥补） | ⭐⭐⭐⭐⭐ |
| 体积 | ~15MB+ | ~6MB |
| 管理页集成 | 需自建容器并挂载 socket | 原生支持 |
| 多架构 | 镜像自带 | 官方 zip 自带 |
| 长期维护 | 换 tag | 跟随 release 换二进制 |
| 综合推荐 | 备选 | ✅ 主线 |

---

## 五、推荐方案设计

### 5.1 交付形态

两个 FPK，同一套源码：

```
rustdesk-server-x86.fpk   # manifest: platform=x86，内含 bin/amd64/*
rustdesk-server-arm.fpk   # manifest: platform=arm，内含 bin/arm64/* + bin/armv7/*
```

### 5.2 包内结构

```
rustdesk-server/                  # 源码工程（本地，D:\RustDeskServer\src\...）
├── manifest                      # platform 由构建脚本注入
├── ICON.PNG / ICON_256.PNG
├── LICENSE                       # AGPL-3.0 全文
├── config/
│   ├── privilege                 # run-as=package
│   └── resource                  # data-share: rustdesk/backup（可选）
├── cmd/
│   ├── main                      # start/stop/status（核心）
│   ├── install_init / install_callback
│   ├── upgrade_init / upgrade_callback
│   ├── uninstall_init / uninstall_callback
│   └── config_init / config_callback
├── wizard/
│   ├── install                   # 公网地址、是否强制中继、端口
│   └── config                    # 运行期可改项
├── app/
│   ├── ui/
│   │   ├── config                # 网关入口 rustdesk.main
│   │   ├── images/icon_{64,256}.png
│   │   └── index.html …          # 管理页前端（静态）
│   └── server/
│       ├── ui_server.py          # 网关后端（Python 标准库）
│       ├── bin/amd64|arm64|armv7/{hbbs,hbbr,rustdesk-utils}
│       └── templates/
└── scripts/build.py              # 双架构一键打包
```

### 5.3 manifest（关键字段）

```ini
appname               = rustdesk-server
version               = 1.1.16-1
display_name          = RustDesk Server
desc                  = 自建 RustDesk 远程桌面服务器（ID/中继）。装完即用，内置管理页可查看密钥、在线设备与连接自检。
source                = thirdparty
platform              = x86          # arm 包为 arm
maintainer            = <你>
distributor           = <你>
os_min_version        = 1.1.3100     # 统一网关最低要求
desktop_uidir         = ui
desktop_applaunchname = rustdesk.main
service_port          = 21116
checkport             = false        # 多端口，自行检查
ctl_stop              = true
# 运行时依赖：无（管理页只用 fnOS 自带的 /usr/bin/python3）
disable_authorization_path = true    # 不需要用户文件授权
```

### 5.4 `cmd/main` 核心逻辑

```
start:
  1. 选架构：uname -m → x86_64→amd64 / aarch64→arm64 / armv7l→armv7
  2. 端口预检：21115(tcp) 21116(tcp/udp) 21117(tcp) 21118(tcp) 21119(tcp)
     冲突 → 写 TRIM_TEMP_LOGFILE「端口 21117 已被进程 xxx 占用」+ exit 1
  3. mkdir -p ${TRIM_PKGVAR}/{data,logs,run}
  4. cd ${TRIM_PKGVAR}/data         # 密钥与 sqlite 落在此处，升级不丢
  5. hbbr  -p 21117            （> logs/hbbr.log 2>&1 &，记 pid）
  6. hbbs  -p 21116 -r <公网/内网地址>:21117   （> logs/hbbs.log 2>&1 &，记 pid）
  7. python3 ui_server.py --socket ${TRIM_APPDEST}/app.sock --prefix /app/rustdesk &
  8. 写 pid 文件；等待 2s 复查进程存活，失败则输出最后 20 行日志到 TRIM_TEMP_LOGFILE

stop:  TERM → 等待 5s → KILL 兜底；删除 app.sock 与 pid
status: 两个 pid 均存活 且 app.sock 存在 → exit 0，否则 exit 3
```

要点：
- **首启自动生成密钥**：`hbbs` 默认 `KEY=-`，工作目录无密钥时自动生成 `id_ed25519(.pub)`（已实测，日志有 `Private/public key written to ...`）。
- **`-r` 留空可自动推导**：不指定时客户端按「连接到的 ID 服务器地址 + 21117」推导中继，内网/同机部署无需配置；仅当中继与 ID 服务器不同地址或非标端口时才需要 `-r`。
- 日志按天/按大小切割非必需，但 `var` 目录会持续增长，建议在 `config_callback` 或 UI 里提供「清理日志」。

### 5.5 管理页（统一网关）功能清单

| 模块 | 内容 | 数据来源 |
|---|---|---|
| 概览 | hbbs/hbbr 运行状态、运行时长、版本号 | pid + `--version` |
| 服务端信息 | **公钥**（一键复制）、ID 服务器地址、中继地址、端口清单 | `id_ed25519.pub` + 网卡枚举 + wizard 值 |
| 客户端配置 | 可复制的配置片段 / 二维码（手机端扫码导入） | 上述组合 |
| 设备列表 | ID、备注、首次注册时间、最后在线、平台信息 | SQLite `peer` 表（实测字段：`guid,id,uuid,pk,created_at,user,status,note,info`） |
| 连接自检 | 逐端口可达性 + 打洞检查 | `rustdesk-utils doctor <host>`（实测输出 21115–21119 逐项 OK/ERROR） |
| 日志 | hbbs/hbbr 最近 N 行 | `tail` |
| 设置 | 强制中继（`always-use-relay Y/N`）、日志级别、重新生成密钥（危险操作二次确认） | `hbbs` 的 loopback console / `rustdesk-utils genkeypair` |

> 实测亮点：`rustdesk-utils doctor 192.168.1.10` 在标准端口下逐条返回 `TCP Port 2111x: OK in 0 ms`，21114 报 ERROR（Pro 专属，预期）。这直接把「自检」做成一个按钮即可，**这是选择标准端口 21115–21119 而非自定义端口的强理由**（doctor 的端口是硬编码的）。

### 5.6 权限建议

- `run-as=package` + 专用用户 `rustdesk`。
- 管理页仅管理员可见：`allUsers=false` + `control.accessPerm=readonly`（同机 `gopeed` / `fndepot` 的做法），因为页面暴露服务器公钥与设备列表。
- 网关会注入 `X-Trim-Isadmin`，后端对写操作（改配置、重启、换密钥）必须校验 `Isadmin=true`。
- **注意**：管理页以 package 用户运行，**无权**直接调用 `cmd/main`（需 root）。因此「重启服务」按钮有两条实现路径：
  1. 降级方案（默认）：按钮置灰 + 文案引导用户到「应用中心 → RustDesk Server → 重启」；
  2. 增强方案：`install_callback` 写入 `/etc/sudoers.d/rustdesk-ui`，仅允许 package 用户免密执行 `cmd/main start|stop|restart`。需在真实设备上验证 fnOS 是否允许（未验证，列为实施阶段第一个待确认项）。

### 5.7 构建流水线（双架构）

```bash
# 1) 下载官方资产（版本号集中在一处）
VER=1.1.16
curl -LO .../rustdesk-server-linux-amd64.zip
curl -LO .../rustdesk-server-linux-arm64v8.zip
curl -LO .../rustdesk-server-linux-armv7.zip

# 2) 组装两个包目录（复用同一份 manifest 模板，仅替换 platform 与 bin/）
python scripts/build.py --arch x86   # → app/server/bin/amd64/*，manifest platform=x86
python scripts/build.py --arch arm   # → app/server/bin/{arm64,armv7}/*，manifest platform=arm

# 3) fnpack 打包（本地无 fnpack 时，ssh 到测试机打包后取回）
fnpack build --directory build/x86   # → rustdesk-server-x86.fpk
fnpack build --directory build/arm   # → rustdesk-server-arm.fpk
```

> 本机（Windows）没有 fnpack，但官方提供 `fnpack-1.2.3-windows-amd64`；测试机上已有 `fnpack 1.2.4`。两条路都可用。

---

## 六、实测验证记录

在 192.168.1.10（fnOS 1.2.1010）上完成，测试后已清理进程与临时目录。

| # | 验证项 | 方法 | 结果 |
|---|---|---|---|
| 1 | 系统环境 | `uname -a` / `/etc/trim/etc/version` | `6.18.18.c1186-trim`，fnOS **1.2.1010**，x86_64，glibc 2.36 |
| 2 | 打包工具 | `fnpack --version` / `which appcenter-cli` | `fnpack 1.2.4`、`appcenter-cli` 均在 `/usr/local/bin` |
| 3 | 二进制下载 | GitHub Release v1.1.16 | 成功，amd64 zip 6.0MB |
| 4 | 二进制类型 | `file` / `ldd` | `ELF 64-bit LSB pie executable, x86-64, static-pie linked, stripped`；`ldd: statically linked` |
| 5 | 运行验证 | `hbbs -p 32116 -r ...:32117` + `hbbr -p 32117` | 启动成功，`ss` 显示 32115/32116(tcp+udp)/32118/32117/32119 全部监听 |
| 6 | 密钥生成 | 查看工作目录 | 自动生成 `id_ed25519`(88B) / `id_ed25519.pub`(44B) |
| 7 | 数据库 | Python sqlite3 读取 | 自动创建 `db_v2.sqlite3`(WAL)，表 `peer(guid,id,uuid,pk,created_at,user,status,note,info)` |
| 8 | 标准端口 | 默认 21115–21119 | 全部正常绑定，无冲突 |
| 9 | 连通自检 | `rustdesk-utils doctor 192.168.1.10` | 21115/21116/21117/21118/21119 全部 `OK in 0 ms`；21114 ERROR（Pro 专属，符合预期） |
| 10 | ARM 二进制 | `file arm64v8/hbbs` | `ELF 64-bit LSB executable, ARM aarch64, statically linked, stripped` ✅ |
| 11 | Docker 路线 | `docker pull` + `run --entrypoint hbbs --version` | 拉取成功，返回 `hbbs 1.1.16`，镜像 amd64/13MB；清单含 arm64、armv7 |
| 12 | 模板骨架 | `fnpack create` | 生成 manifest / config / cmd / wizard / app/ui 全套，默认 `platform=x86`、`run-as=package` |

**未验证项（需后续补）**：ARM 真机运行（x86 测试机无法执行 aarch64）、统一网关实际转发、FPK 实际安装与桌面入口、sudoers 免 root 重启。

---

## 七、风险清单

| 等级 | 风险 | 影响 | 对策 |
|---|---|---|---|
| 🔴 高 | **多端口 vs 单 service_port** | manifest 只认一个端口，端口冲突时应用「装上了但连不上」 | `checkport=false` + `cmd/main` 逐个预检并给可读错误；UI 提供端口占用诊断 |
| 🔴 高 | **公网可用性依赖用户端口映射** | 用户以为装上就能外网用，实际需在路由器映射 5 个端口 | 安装向导 + 管理页明确列出「需转发：21115-21119/TCP、21116/UDP」；UI 集成 `doctor` 自检并给出结论 |
| 🟠 中 | **AGPL-3.0 合规** | 打包分发 AGPL 二进制属于分发行为，需提供源码 | 包内附 LICENSE 全文与上游 commit 链接；封装脚本与管理页同样以 AGPL-3.0 开放 |
| 🟠 中 | **fnOS 防火墙** | 用户若开启防火墙（`fw.conf`），默认只放行 80/443/445 等 | 默认 `enable:false` 不拦截；在文档与 UI 中提示需放行 21115-21119；必要时引导用户在「安全性」里加规则 |
| 🟠 中 | **升级丢密钥/设备库** | 换包若把数据放 `target/` 会全部丢失 | 强制 cwd 指向 `${TRIM_PKGVAR}/data`，`upgrade_init` 校验并迁移旧路径 |
| 🟡 低 | ARM 机型的 armv7 / arm64 差异 | 老机型跑不了 arm64 | arm 包内置两套二进制，`uname -m` 选择 |
| 🟡 低 | 端口 21115-21119 被其他应用占用 | 启动失败 | 预检 + 明确报错；wizard 允许改端口（但会牺牲 doctor 自检） |
| 🟡 低 | 管理页无权重启服务 | 体验打折 | 见 5.6，先做降级方案，sudoers 方案作为增强 |
| 🟢 低 | 日志无限增长 | 占满 var 目录 | UI 提供清理；`config_callback` 可加 logrotate |

---

## 八、实施计划

| 阶段 | 内容 | 产出 | 预估 |
|---|---|---|---|
| P0 骨架 | `manifest`/`config/*`/`wizard/*`/图标；`cmd/main` 启停与端口预检；`fnpack build` 出 x86 包 | 能装、能启停、能用官方 RustDesk 客户端连上 | 0.5–1 天 |
| P1 管理页 | 网关后端 `ui_server.py` + 前端页面（状态/密钥/配置/设备/自检/日志） | `/app/rustdesk-server` 可访问，功能齐全 | 1–2 天 |
| P2 双架构 | 构建脚本改造，产出 arm 包；真机或 qemu 验证 | `rustdesk-server-arm.fpk` | 0.5 天 |
| P3 打磨 | 中英文案、首次启动引导、卸载保留数据选项、升级路径、应用中心素材 | 可提交/可分发版本 | 1 天 |

**首个可安装 PoC：P0 完成即可（1 天内）。**

---

## 九、验收清单

- [ ] x86 / arm 两个 FPK 均能在应用中心手动安装成功
- [ ] 桌面图标可打开管理页（`/app/rustdesk-server`），未登录 NAS 时被拦截
- [ ] 管理页显示公钥、ID 服务器地址、中继地址，可一键复制
- [ ] RustDesk 客户端配置该服务器后可注册 ID、可建立远程连接（内网直连 + 中继两条路径都测）
- [ ] 应用中心「停止/启动」后服务恢复正常，状态显示正确
- [ ] 重启 NAS 后应用能自启并恢复（密钥与设备库不丢）
- [ ] 端口被占用时，安装/启动提示可读错误而非静默失败
- [ ] `doctor` 自检在标准端口下全绿
- [ ] 升级到新版本 FPK 后密钥、设备列表、配置均保留
- [ ] 卸载时可选保留 `var` 数据
- [ ] 包内 LICENSE / 源码链接可访问（AGPL 合规）

---

## 十、结论

1. **技术无实质障碍**：RustDesk Server 的两个核心进程是零依赖静态二进制，已在目标系统上实测跑通，端口、密钥、数据库全部符合预期；x86 与 ARM 官方均有现成产物。
2. **fnOS 侧完全匹配**：Native 应用模型 + 统一网关 + package 权限，能覆盖全部需求；唯一需要绕开的是「单 service_port」限制，用 `checkport=false` + 自检即可解决。
3. **真正的难点不在打包，而在「把服务变成产品」**：多端口映射的用户教育、公网可达性自检、密钥/设备可视化——这三件事恰好是 FPK 化之后最有价值的增量，也是工作量所在。
4. **建议按 Native 主线推进，P0 优先出可安装包**，用真实 RustDesk 客户端打通一次连接，再投入管理页开发；Docker 方案保留为备选/快速对比。

---

## 十一、实施结果：Native + 双栈（P0 已落地）

分析完成后已直接进入实现，并在一台真实 fnOS 设备上跑通了「打包 → 安装 → 运行 → 自检」全链路。

### 11.1 交付物

| 产物 | 路径 | 说明 |
|---|---|---|
| 工程源码 | `rustdesk-server-fpk/` | fnpack 工程 + 构建/部署脚本 + 管理页 |
| x86 安装包 | `rustdesk-server-fpk/dist/rustdesk-server-x86.fpk` | 6.2 MB，内含 amd64 三件套 |
| arm 安装包 | `rustdesk-server-fpk/dist/rustdesk-server-arm.fpk` | 11.4 MB，内含 arm64 + armv7 两套 |
| 管理页 | `pkg/app/ui/index.html` + `pkg/app/server/ui_server.py` | 纯标准库 Python 后端，无第三方依赖 |

### 11.2 双栈实现要点

| 层次 | 做法 | 依据 |
|---|---|---|
| 服务监听 | 不干预，沿用上游 `::` 通配绑定 | 实测 fnOS `net.ipv6.bindv6only=0`，`::` 同时接受 IPv4 |
| 中继地址 | **默认不传 `-r`** | 客户端以「连上的 ID 服务器地址 + 21117」推导中继，随客户端所用协议自适应 |
| 管理页 | 走统一网关（Unix Socket），与协议栈无关 | 用户用 v4 还是 v6 访问 NAS，页面自动同栈 |
| 地址枚举 | `ip -o addr show scope global`，跳过 docker/br-/veth | 管理页同时给出 IPv4 与 IPv6，可切换复制 |
| 端口预检 | `ss -H -tln/-uln` 一次覆盖双栈 | 任一栈被占用即判定冲突并报可读错误 |
| 连通自检 | `rustdesk-utils doctor <host>` | 自动识别 v4/v6，逐端口返回 OK/ERROR |

### 11.3 验收记录（测试机 192.168.1.10 / fnOS 1.2.1010）

| # | 项目 | 结果 |
|---|---|---|
| 1 | `fnpack build` 打包 x86 | ✅ 6.2 MB，一次通过（修正入口 ID 前缀后） |
| 2 | 应用中心安装 | ✅ `Installation complete`；1.1.16-7 起取消 `python312` 依赖，安装体积减少约 777MB |
| 3 | 启动与进程身份 | ✅ hbbs / hbbr / ui_server 全部以 **`rustdesk` 普通用户**运行，无 root |
| 4 | 端口 | ✅ 21115/21116(TCP+UDP)/21117/21118/21119 全部监听 |
| 5 | IPv4 连通 | ✅ 五端口全通 |
| 6 | **IPv6 连通** | ✅ 五端口全通（`Is IPV6: true`，对 `2001:db8:...` 实测） |
| 7 | 管理页后端 | ✅ `--unix-socket` 直连，`/api/status` 返回服务状态、公钥、双栈地址、端口表 |
| 8 | 权限校验 | ✅ 无 `X-Trim-Isadmin` 的写请求返回 403 |
| 9 | 自检接口 | ✅ 返回「全部端口可达」，并自动忽略 Pro 专属的 21114 |
| 10 | 配置保存 | ✅ 写入 `etc/settings.env`，格式校验生效 |
| 11 | 密钥/设备库持久化 | ✅ 卸载 → 重装后公钥不变（`7Fk3Qm9vT2pLx...`），`db_v2.sqlite3` 保留 |
| 12 | ARM 包 | ✅ 11.4 MB，`arm64`/`armv7` 均为静态 ELF，`platform = arm` |
| 13 | 管理页渲染 | ✅ 无头浏览器截图核对，三卡片/端口表/设备表/日志面板布局正常 |
| 14 | 服务器地址默认值 | ✅ 优先「已保存的域名」→ 其次「当前登录域名」→ 最后才用网卡 IP；可手动改并保存 |
| 15 | 停止无残留 | ✅ `stop` 4.1 秒完成，端口与进程全部释放，可立即重新启动 |

### 11.4 实施中踩到的坑（已修复，供后续复用）

1. **入口 ID 必须带 appname 前缀**：`rustdesk.main` 被 fnpack 拒绝，必须 `rustdesk-server.main`。
2. **`TRIM_APPDEST` 是真实路径**（`/vol1/@appcenter/xxx`），不是 `/var/apps/xxx/target`。
   因此不能用 `${TRIM_APPDEST}/../cmd` 推导生命周期脚本，必须用 `/var/apps/{appname}/cmd/main`。
3. **hbbs 需要可写的 `$HOME`**：否则启动时报 `Failed to store config: Failed to create directory`。
   解法是在启动前 `export HOME=${TRIM_PKGHOME}`（并在安装回调里 chown）。
4. **应用中心不覆盖同名同版本文件**：`install-fpk` 对已存在应用不替换 `target/` 内容，
   开发迭代必须「卸载 → 安装」，版本号也要递增，否则改了代码装上去还是旧的。
5. **启动竞态**：`ui_server` 的 Socket 是异步创建的，`status` 在 socket 出现前会返回 3，
   导致应用中心把「刚启动」误判为启动失败（code 10500）。解法是 `start` 里等 Socket 就绪再返回。
6. **网关会先校验 token 再解析应用名**：未登录时 `/app/{任意名}` 都返回 `invalid token`，
   所以命令行无法自行验证网关路由，必须登录浏览器点图标。
7. **`stop` 必须快**：应用中心对生命周期脚本有超时，逐个进程等 5 秒会被打断，
   留下占用端口的残留进程，下次启动直接失败。改为「并发发 TERM → 整体等 3 秒 → KILL → 端口兜底」，
   实测 4.1 秒完成且零残留。
7. **`stop` 必须快**：应用中心对生命周期脚本有超时，逐个进程等 5 秒会被打断，
   留下占用端口的残留进程，下次启动直接失败。改为「并发发 TERM → 整体等 3 秒 → KILL → 端口兜底」，
   实测 4.1 秒完成且零残留。

### 11.5 服务器地址策略（客户端配置）

RustDesk 客户端需要填「ID 服务器」，而这个地址最容易出错：NAS 的内网 IP 会随 DHCP 变化，
外网 IP 更会变。因此管理页的地址取值优先级设计为：

1. **已保存的默认地址**（`PUBLIC_HOST`，用户在页面上手动设过就用它）
2. **当前访问域名**（`location.hostname`，即用户此刻登录 NAS 所用的地址）
3. 最后才回落到网卡 IPv4 / IPv6

同时给出 IPv4 / IPv6 快捷切换 chips；当地址是纯 IP 时显示橙色提示，
引导用户改成固定域名（飞牛远程访问域名 / DDNS）后再「保存为默认地址」。

### 11.6 剩余待办

- [ ] **ARM 真机运行验证**（本环境无 ARM 设备，Docker 也未注册 binfmt；可安装 `qemu-user-static` 模拟或借一台 ARM 机型）
- [ ] 浏览器登录后点桌面图标，确认网关转发与 `X-Trim-*` 头透传
- [ ] 用真实 RustDesk 客户端完成一次 ID 注册 + 直连 + 中继（走 P2P 失败路径）连接
- [ ] 应用中心上架素材（截图、更新说明、隐私说明）
