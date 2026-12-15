# RustDesk Server for 飞牛 fnOS（Native FPK）

把 [rustdesk-server](https://github.com/rustdesk/rustdesk-server) 的官方 OSS 版
（`hbbs` + `hbbr`）封装成飞牛 fnOS 原生应用，**IPv4 / IPv6 双栈**监听，
并补上 OSS 版缺失的管理页。

- 应用包名：`rustdesk-server`
- 上游版本：`1.1.16`（官方静态二进制，未修改、未重编译）
- 架构：`x86_64`（amd64）与 `ARM`（arm64 + armv7）合并在**单一安装包**内，运行时按 CPU 自动选择
- 权限：`run-as=package`，专用用户 `rustdesk`，**不需要 root**
- 运行时依赖：**无**。hbbs/hbbr 是静态二进制；管理页只用 fnOS 自带的 `python3`，无需安装任何额外应用
- 入口：统一网关 `/app/rustdesk-server`（复用 NAS 域名 + 登录态）

![管理页](docs/images/ui-1.1.16-19.png)

<sub>管理页：服务状态、公钥、客户端配置、端口自检、设备列表与日志（截图中的地址与公钥均为占位值）</sub>

---

## 一、双栈是怎么做的

| 层次 | 实现方式 | 说明 |
|---|---|---|
| hbbs / hbbr 监听 | 上游默认绑定 `::` 通配 | 系统 `net.ipv6.bindv6only=0` 时自动同时接受 IPv4，实测 21115–21119 全端口 v4/v6 均可连 |
| 中继地址 | **默认不传 `-r`** | 客户端按「自己连上的 ID 服务器地址 + 21117」推导中继，天然跟随 v4/v6，避免中继写成单一栈导致另一栈不通 |
| 管理页入口 | 统一网关（Unix Socket） | 用户用哪个协议访问 NAS，页面就走哪个协议，无栈依赖 |
| 地址展示 | `ip -o addr show scope global` | 同时枚举 IPv4 与 IPv6（跳过 docker/br-/veth 等虚接口），管理页可切换复制 |
| 端口预检 | `ss -H -tln` / `-uln` | 一次检查同时覆盖 v4 与 v6 监听，任一栈被占用即判定冲突 |
| 连通自检 | `rustdesk-utils doctor <host>` | 自动识别目标地址是 v4 还是 v6，逐端口返回可达性 |

> 只有在「ID 服务器与中继不在同一地址」时，才通过向导填写 `RELAY_HOST`（可填域名或 IPv6 字面量）。

## 二、端口

| 端口 | 协议 | 用途 |
|---|---|---|
| 21115 | TCP | NAT 类型检测（hbbs 的 PORT-1） |
| 21116 | TCP + **UDP** | ID 注册 / 心跳 / UDP 打洞（hbbs 主端口） |
| 21117 | TCP | 中继（hbbr 主端口） |
| 21118 | TCP | hbbs WebSocket |
| 21119 | TCP | hbbr WebSocket |

- 21114 是 **Pro 版**控制台端口，开源版不监听，管理页自检会自动忽略并提示。
- 公网使用需在路由器 / 防火墙放行：`21115-21119 TCP` + `21116 UDP`。
- 上表是**默认值**。ID 端口与中继端口可在管理页「设置」或安装向导里改：
  - hbbs 改 `-p` 后，NAT 检测端口自动变成 `PORT-1`，WebSocket 变成 `PORT+2`；
  - hbbr 改 `-p` 后，WebSocket 自动变成 `PORT+2`；
  - 管理页的端口表、端口自检、客户端配置里的 ID/中继地址都会跟着变。
  - ⚠️ RustDesk 客户端默认按 **21117** 推导中继；改了中继端口后，请把「中继地址」填成对外域名，或在客户端手动填写 `地址:新端口`。

## 三、安装

到 [Releases](../../releases) 下载 **`rustdesk-server.fpk`** 即可，一个包同时支持 x86_64 与 ARM（内含 amd64 / arm64 / armv7 三套二进制，运行时自动选择）。

> 说明：自 v1.1.16-19 起，Releases 里的包使用**开发者证书签名**（包内含 `META-INF/signature.json`、
> `META-INF/checksums.json` 与 `META-INF/developer.crt`），安装时不再提示「未经验证的应用」。
> 更早的 v1.1.16-18 及以前为未签名包；v1.1.16-20 起 x86 与 ARM 合并为单一安装包。本地调试仍可用 `fnpack build --nosign`，签名的具体步骤见「五、常用命令」。

### 方式 A：应用中心手动安装

打开飞牛「应用中心 → 手动安装」，选择 `.fpk` 文件。安装向导里可以填写对外访问地址
（不确定可留空，装完在管理页里改），完成后从桌面图标进入。

### 方式 B：命令行安装

```bash
# config.env 可省略，省略时使用安装向导的默认值
cat > config.env <<'EOF'
wizard_public_host=
wizard_ipv6_enable=true
wizard_relay_host=
wizard_always_relay=false
EOF

appcenter-cli install-fpk rustdesk-server.fpk --env config.env
appcenter-cli start rustdesk-server
appcenter-cli list | grep rustdesk
```

### 安装之后

1. 打开桌面图标 → 管理页，复制「服务器地址 / 中继服务器 / Key」填到 RustDesk 客户端；
2. 只在局域网用：直接填管理页给出的内网地址即可；
3. 要公网用：在路由器 / 防火墙放行 `21115-21119 TCP` 与 `21116 UDP`，并在管理页把服务器地址设成你的固定域名；
4. 卸载会保留 `@appdata` 下的密钥与设备库，重装后客户端无需重新配置。

## 四、目录结构

```
rustdesk-server-fpk/
├── pkg/                     # fnpack 工程源（不含二进制）
│   ├── manifest             # platform 由构建脚本改写为 all
│   ├── ICON.PNG / ICON_256.PNG
│   ├── LICENSE              # AGPL-3.0 全文
│   ├── config/{privilege,resource}
│   ├── cmd/                 # 9 个生命周期脚本
│   ├── wizard/{install,config}
│   └── app/
│       ├── ui/{config,index.html,images/}
│       └── server/ui_server.py
├── vendor/{amd64,arm64,armv7}/   # 官方二进制（fetch_bins.py 下载）
├── scripts/
│   ├── fetch_bins.py        # 下载官方 Release
│   ├── build.py             # 组装 build/all（单一包：amd64 + arm64 + armv7）
│   ├── deploy.py            # 打包 + 上传 + 安装到测试设备
│   └── make_icons.py        # 生成图标
├── docs/
│   ├── feasibility-zh.md    # 可行性分析与实测记录
│   ├── forum-post-zh.md     # 飞牛论坛发布稿（含更新日志）
│   └── images/              # 管理页截图
├── _verify/                 # 本地校验脚本与临时截图（不入库）
├── build/                   # 组装产物（fnpack 工程目录，不入库）
└── dist/                    # 最终 .fpk（不入库，见 Releases）
```

安装后运行时布局：

```
/var/apps/rustdesk-server/
├── target/                  -> /vol1/@appcenter/rustdesk-server
│   ├── server/{bin/{amd64|arm64|armv7}/,ui_server.py}
│   ├── ui/{config,index.html,images/}
│   └── app.sock             # 网关 Socket
├── etc/settings.env         # 配置（向导与管理页共用，重装不重置）
└── var/{data,logs,run}      # data: 密钥 + 设备库（升级/重装不丢）
```

## 五、常用命令

```bash
# 1. 拉取官方二进制（amd64 + arm64 + armv7）
python scripts/fetch_bins.py

# 2. 组装单一 fnpack 工程（build/all，含 amd64 + arm64 + armv7）
python scripts/build.py

# 3. 在装有 fnpack 的机器上打包
#    注意：fnpack 1.3.4 起默认使用开发者证书签名，未配置证书会直接报错。
#    正式分发 / 上架应用中心应先导入证书：
#      fnpack cert import -c <证书文件> -k <私钥文件>
#      fnpack cert status
#    仅本地调试才用 --nosign，产物只能手动安装，飞牛会提示「接受签名风险」。
fnpack build --directory build/all     # -> rustdesk-server.fpk

# 本地调试（未签名，仅手动安装）
fnpack build --directory build/all --nosign

# 4. 一键部署到测试设备（需本机能 ssh 到设备）
export NAS_HOST=192.168.1.10      # 换成你的飞牛设备地址
export NAS_USER=root
export NAS_PASS=your-password     # 用 OpenSSH + 公钥登录时可省略
python scripts/deploy.py
```

设备端操作：

```bash
appcenter-cli install-fpk rustdesk-server.fpk --env config.env
appcenter-cli start rustdesk-server
appcenter-cli list | grep rustdesk
```

## 六、管理页

统一网关入口：`https://<nas>/app/rustdesk-server`（仅管理员可见）

- 服务状态（hbbs / hbbr 运行时长、版本）
- 服务器公钥（一键复制），并显示 Key 来源（自动生成 / 已更换）
- **服务器地址**：默认取「当前访问的域名」（即你在浏览器里登录 NAS 用的地址），
  也可手动改成任意域名/IP；改动后可「保存为默认地址」写入 `PUBLIC_HOST`，
  下次打开自动用它。下方 chips 可一键切到 IPv4 / IPv6。
  用 IP 访问时会给出橙色提示，提醒 IP 会变、建议换固定域名。
- 客户端配置三件套：ID 服务器 / 中继服务器 / Key，随上面的地址实时联动，可逐个复制
- 端口连通自检（`rustdesk-utils doctor`，21114 自动忽略）
- 已注册设备列表：读 `db_v2.sqlite3` 的 `peer` 表，显示设备 ID、最近 IP、首次注册时间；
  备注可直接在表格里编辑（回车或失焦保存，Esc 取消），存在 `etc/peer-notes.json`，
  不写 hbbs 的数据库，升级 / 重装都不丢
- 日志查看（hbbs / hbbr / 管理页 / 生命周期）
- 设置：中继地址、ID/中继端口、服务器 Key（一键生成新密钥对）、强制中继、是否展示 IPv6
- 启动 / 停止 / 重启（写操作需网关注入的 `X-Trim-Isadmin: true`）

后端只依赖 Python 标准库，通过 Unix Socket 提供服务，
并校验网关注入的 `X-Trim-Userid` / `X-Trim-Isadmin` / `X-Trim-Username`。

## 七、Key 与端口

端口和 Key 都在「设置」里改，保存后点「保存并重启」生效。

**Key**

- 首次启动自动生成 `id_ed25519`，不需要手动填写；页面只展示客户端要填的**公钥**。
- 点「生成新密钥对」后，私钥只暂存在内存、不显示在页面，直接给出新的**客户端公钥**；
  点「保存并重启」后页面会回读 hbbs 实际生效的 Key，并明确告诉你和生成的是否一致。
- 管理页不提供「换回原 Key」的入口：生成并保存后新 Key 即固定，客户端需要同步改成新 Key。
  原 Key 文件 `data/id_ed25519` 不会被覆盖，确需还原时编辑 `etc/settings.env` 去掉 `SERVER_KEY` 一行再重启服务。
- Key 不是每次重装都重新生成：只有应用数据目录的 `data/id_ed25519` 不存在时才会生成一次，
  升级、卸载重装都会沿用（`uninstall_callback` 不删 `data`）。删掉该目录或换机迁移没带 `data` 才会换 Key。
- **重装 / 恢复安装不会重置配置**：`install_callback` 只补齐 `etc/settings.env` 里缺失的项，
  已有值一律保留，因此管理页里改过的 Key、ID / 中继端口、中继地址，卸载重装后仍然有效。
  要改这些值请走「应用设置」里的配置向导或管理页（这两处是显式保存）。
- 「仅保存」只写配置、不重启服务，当前 hbbs 仍在用旧 Key，页面会提示需要「保存并重启」才生效。
- 配置写在 `etc/settings.env`，权限 `0600`。Key 属于敏感信息，别公开分享。

**端口**

- ID 服务端口（hbbs）默认 `21116`，中继端口（hbbr）默认 `21117`，可独立修改。
- 端口表与自检会自动按 `PORT-1 / PORT / PORT+2` 展开，不需要手填 5 个端口。
- 改完记得同步改防火墙 / 路由器映射；如果中继端口不是 21117，
  在「中继地址」里填对外域名，页面会把 `域名:新端口` 显示给客户端。
- 想恢复默认值，把端口输入框清空再保存即可。

## 八、已知限制

1. **应用中心不覆盖同名同版本文件**：`appcenter-cli install-fpk` 对已安装的同名应用
   不会替换 `target/` 下的文件。开发迭代请用「卸载 → 安装」（`deploy.py` 已内置），
   `@appdata` 下的密钥、设备库与 `etc/settings.env` 都会保留（安装脚本只补齐缺失项）。
2. **ARM 未做真机运行验证**：本环境无 ARM 设备、Docker 也未注册 binfmt，仅校验了
   ELF 架构（aarch64 / armhf，均静态链接）与包结构。首次上 ARM 机型请按「验收清单」跑一遍。
3. **网关最终访问需登录态**：`/app/rustdesk-server` 由飞牛网关鉴权，命令行无法伪造
   token，需在浏览器中登录 NAS 后点桌面图标验证。
4. **21114 端口**：Pro 版专用，开源版不监听，自检会显示 ERROR 但已排除在判定外。

## 九、许可证

上游 `hbbs` / `hbbr` / `rustdesk-utils` 为 **AGPL-3.0**，本包原样分发官方二进制，
`pkg/LICENSE` 为 AGPL-3.0 全文。封装脚本与管理页同样以 AGPL-3.0 提供；
修改后再分发时请一并公开源码。
