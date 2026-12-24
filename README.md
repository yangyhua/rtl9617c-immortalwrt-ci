# rtl9617c-immortalwrt-ci

针对 Realtek **RTL9617C (Taurus)** PON SoC 设备的固件自动构建与发布仓库，提供 **标准版（main）** 与 **极简版（dev）** 两套固件。

本仓库 fork 自 [crysister/rtl9617c-immortalwrt](https://github.com/crysister/rtl9617c-immortalwrt)（基于 ImmortalWrt / Linux 6.18 的 RTL9617C target），在此基础上提供：

- **每日自动同步上游**：每天北京时间 03:00 自动 merge 上游 crysister master 到 main，随后把 main 合并进 dev，两个分支保持代码最新且源码树一致
- **同步后自动构建**：Sync Upstream 合并推送 main 后通过 workflow_dispatch API 自动触发标准版固件构建，同时把 main 合并推送 dev 并自动 dispatch 极简版固件构建（dev 只读复用 main 已有缓存），两分支全链路无人值守
- **自动构建发布**：构建成功直接发布以日期为版本号的 Release（YYMMDD 格式，如 `261216`）
- **标准版（main）**：单次编译产出全部 8 个设备，集成网络增强包、猫点饭主题与家庭网络仪表盘
- **极简版（dev）**：面向全部 8 个设备的轻量固件，同样单次编译出全部设备，只保留 LuCI（简体中文）+ Argon 主题，仅额外添加 tcpdump，不含 DNS 三件套 / PassWall2 / Usque / WireGuard 等附加组件
- **多层编译缓存**：main 保存 toolchain / host / ccache / Go 构建 / Go 模块缓存；dev 只读复用 main 的 toolchain / host / ccache，不重复占用仓库配额（详见 CI 工作流一节）

## 版本对比

| 版本 | 分支 | 支持设备 | 默认主题 | 内置网络增强 | 发布形式 |
|---|---|---|---|---|---|
| **标准版** | `main` | 全部 8 个设备 | 猫点饭 | smartdns / AdGuard Home / PassWall2 / Usque / EasyTier | `Release <日期>` |
| **极简版** | `dev` | 全部 8 个设备 | Argon | 无（仅 tcpdump） | `Dev <日期>`（tag `dev-<日期>`） |

## 支持设备

标准版（main）与极简版（dev）均支持以下 8 个设备；区别仅在包集（极简版不含内置网络增强与附加主题）。

| 设备 | 变体 | 包集 |
|---|---|---|
| Youhua PT1500-H10 | 2.5G | 公共 + FXS 语音 |
| Youhua PT1500-H01 | 2.5G | 公共 |
| Youhua PT1570-H10-CU | 2.5G | 公共 + WiFi |
| Youhua PT1570-R10 | 4GE | 公共 + WiFi |
| Tianyi TYFZA1 | 2.5G | 公共 + WiFi + FXS |
| Tianyi TYFZA1 | 4GE | 公共 + WiFi + FXS |
| Tianyi TYFZA1 | 2.5G ASIC | 公共 + WiFi + FXS |
| Tianyi TYFZA1 | 4GE ASIC | 公共 + WiFi + FXS |

- **公共包集**（所有设备）：`omcproxy`、`rtl9617c-pon-control`、`rtl9617c-pe-offload`
- **WiFi**（PT1570-H10-CU / PT1570-R10 / TYFZA1 全系）：`kmod-rtw89-8852ce` / `kmod-rtw89-8192xbe` / `kmod-rtl9617c-wfo`
- **FXS 语音**：`kmod-rtl9617c-fxs`
- 默认启用 LuCI 管理界面

## 内置网络增强（标准版）

以下包在标准版（main）所有设备固件中默认启用，均带 LuCI 管理界面。**官方 feed 优先，第三方源码仅补官方缺口且默认锁定 commit（EasyTier 与 PassWall2 例外，动态跟踪最新 release tag 并优先使用官方预编译包）**，通过 `package/` 树或固定 pin 的 feed 接入；极简版（dev）不含这些组件：

| 包 | 说明 | 来源 |
|---|---|---|
| **smartdns** (`luci-app-smartdns`) | 多上游 DNS 并发解析、测速优选 | 官方 packages + luci feed |
| **AdGuard Home** (`luci-app-adguardhome`) | 全网去广告 + DNS 管理 | 官方 packages + luci feed |
| **PassWall2** (`luci-app-passwall2`) | 代理工具箱（nftables 透明代理 + sing-box/xray/SSR/ss-rust 等核心全预装，含 LuCI 界面与中文翻译） | [Openwrt-Passwall/openwrt-passwall2](https://github.com/Openwrt-Passwall/openwrt-passwall2) 最新 release 官方预编译包 |
| **Usque** (`luci-app-usque`) | 通过 MASQUE 协议连接 Cloudflare WARP，换出口 IP | [kenzok8/openwrt-usque](https://github.com/kenzok8/openwrt-usque) feed |
| **EasyTier** (`easytier` + `luci-app-easytier`) | 去中心化异地组网 VPN（含核心 `easytier-core`/`easytier-cli`/`easytier-web` 与 LuCI「VPN → EasyTier」管理页） | [EasyTier/luci-app-easytier](https://github.com/EasyTier/luci-app-easytier) main + [EasyTier/EasyTier](https://github.com/EasyTier/EasyTier) 最新 release tag |
| **猫点饭主题** (`luci-theme-maofan` + `luci-app-maofan` + `maofan-data` + `maofan-stun` + `nlbwmon`) | 默认且唯一 LuCI 主题，含配套家庭网络仪表盘；首次刷机自动设为默认（保留用户已选的其它主题） | [huladabang/luci-theme-maofan](https://github.com/huladabang/luci-theme-maofan) feed |
| **tcpdump** | 命令行抓包（PON/网络调试用） | 官方 packages feed |
| **硬件流控 v2 + 硬件行为审计** (`luci-app-rtl9617c-qos-v2` + `kmod-rtl9617c-dpi`) | 首包七层 DPI（TLS SNI/QUIC/HTTP/OpenAppFilter/BT）、8-VoQ 队列权重热调、POL2 应用/域名硬件限速、64 槽位芯片级硬件审计 | 上游 rtl9617c feed |
| **PE 协处理器看板（NPU）** (`luci-app-rtl9617c-pe`) | 双核 800MHz Taroko PE0/PE1 实时监控、三态角色切换、在线核/密码引擎自检（依赖 `kmod-rtl9617c-pe` + `rtl9617c-pe-offload`） | 上游 rtl9617c feed |
| **终端流量统计** (`luci-app-rtl9617c-client-stats`) | LuCI 状态总览 DHCP 租约追加 IPv6/上传速率/下载速率/总流量列（读取硬件 `hostpol` 计数器，硬件卸载下仍准确） | 上游 rtl9617c_toys feed |
| **定时重启** (`luci-app-autoreboot`) | LuCI「系统 → 定时重启」计划任务（基于 BusyBox crond） | 官方 luci feed |

> **mosDNS 接入方式（保留源码接入，暂不打包）**：`luci-app-mosdns`（含 mosdns 核心 + geo2txt 三件套）仍按 sbwml README 官方方式锁定 commit 克隆进 `package/` 树（其仓库为根级/混合布局，feed 扫描器无法索引）；官方 packages feed 的同名 `mosdns`、`v2ray-geodata` 在 CI 中删除防冲突，Go 工具链使用 sbwml 维护的 `packages_lang_golang` 27.x。`v2ray-geoip`/`v2ray-geosite` 现由 PassWall2 官方预编译包提供，不再克隆 sbwml `v2ray-geodata`；标准版 `.config` 已取消 `CONFIG_PACKAGE_mosdns` / `CONFIG_PACKAGE_luci-app-mosdns`，需要时重新打开即可。
>
> **EasyTier 接入方式（动态跟踪，不锁定版本）**：CI 每次构建克隆 [EasyTier/luci-app-easytier](https://github.com/EasyTier/luci-app-easytier) main 到 `package/easytier`，并查询 [EasyTier/EasyTier](https://github.com/EasyTier/EasyTier) `releases/latest` 的最新 tag 覆盖 `version.mk`（其 tag 比 LuCI 仓库的 tag 更新，后者最新仅 v2.6.4）；因此 `easytier` 核心按 `ARCH=aarch64` 自动下载最新官方预编译包，`luci-app-easytier` 界面与中文翻译随 `CONFIG_LUCI_LANG_zh_Hans` 自动选中，依赖 `kmod-tun`。API 查询失败时回退到 `version.mk` 默认版本；版本未变时 OpenWrt 构建戳与既有缓存自动复用（easytier 不在包级缓存 override 名单中，也不影响静态/工具链指纹），仅在新版发布时重打包 `easytier` APK。
>
> **PassWall2 接入方式（动态最新 release，全量官方预编译包）**：CI 删除上游 luci feed 的 `luci-app-passwall` 与 feeds 中同名的源码包，每次构建查询 [Openwrt-Passwall/openwrt-passwall2](https://github.com/Openwrt-Passwall/openwrt-passwall2) `releases/latest`，下载 `luci-app-passwall2` / `luci-i18n-passwall2-zh-cn` 与 `packages_ipk_aarch64_generic.zip` 中的 14 个核心包，由 `.github/scripts/passwall2_prebuilt.py` 提取二进制与 `Depends`/`Conffiles`/`USERID` 元数据生成 `package/passwall2-prebuilt/*`；展开产物按 `pw2-prebuilt-aarch64_generic-<tag>` 缓存，相同 tag 零下载零重编。固件为 `CONFIG_USE_APK=y`（APK 包管理器）：以官方 IPK 为提取输入（tar.gz 易解析），最终由 OpenWrt 构建系统重新打包为 APK，二进制与同版本官方 APK 完全一致（避免解析 APK 的 ADB 二进制格式），覆盖 sing-box / xray-core / shadowsocks-rust / SSR / geoip / geosite / chinadns-ng / geoview 等，彻底跳过数小时源码编译。旧 `/etc/config/passwall` 配置不会自动迁移到 `/etc/config/passwall2`。

## 固件下载

前往 [Releases](https://github.com/yangyhua/rtl9617c-immortalwrt-ci/releases) 页面：

- **`Release <日期>`（标准版，main 分支产出）**：构建成功即发布，版本号为构建日期（YYMMDD 格式），同一天内多次构建覆盖更新同一 Release；一次包含全部 8 个设备
- **`Dev <日期>`（极简版，dev 分支产出）**：tag 为 `dev-<日期>`，与标准版 Release 完全隔离；包含全部 8 个设备的极简固件，资产文件名带 `-dev` 后缀，可与标准版同置于 Releases 页互不覆盖
- **`v*` tag Release**：手动打 `v` 开头的 tag 可发布固定版本号，便于锁版回退

固件文件名带日期编号：标准版为 `immortalwrt-<YYMMDD>-rtl9617c-generic-<设备>-<类型>.itb`，极简版为 `immortalwrt-<YYMMDD>-rtl9617c-generic-<设备>-<类型>-dev.itb`。

标准版 Release 包含：

- `*sysupgrade.itb` — 升级固件（已刷过本系统时使用）
- `*recovery.itb` — initramfs 救砖/首次刷机固件
- `sha256sums` — SHA256 校验文件
- `config-all-devices.config` — 完整编译配置（8 设备）

极简版 Release（`Dev <日期>`）包含：

- 全部 8 个设备的 `*sysupgrade.itb` 与 `*recovery.itb`（文件名带 `-dev`）
- `sha256sums` — SHA256 校验文件
- `config-dev-all-devices.config` — 极简版编译配置（8 设备）

> **极简版定位**：只保留能上网、能抓包的最小 LuCI 环境（LuCI 简体中文 + Argon 主题 + `tcpdump`），不含 smartdns / AdGuard Home / mosDNS / PassWall2 / Usque / WireGuard 与猫点饭主题/仪表盘，也不含 Go 组件；适合偏好轻量稳定、只想当纯路由/抓包调试使用，或需要自行按需装包的用户。

登录地址：`192.168.1.1` / `immortalwrt.lan`，用户 `root`，无密码。

## 网络配置教程

### 第一步：从原光猫确认参数

更换设备前，先在**原光猫**上抄齐这几项参数——换机后 OLT 不再提供管理界面，这些值只能自查：

| 参数 | 在原光猫哪里看 |
|---|---|
| 宽带账号 / 密码 | 「网络 → WAN 连接」路由型 PPPoE 连接的 PPP 用户名/密码（账号多为手机号） |
| 上网 VLAN | 同一连接的 **VLAN ID** 字段（部分老小区上网不带 VLAN，见下方说明） |
| IPTV 单播 VLAN | 「网络 → WAN 连接」中类型为 IPTV / Other 的连接 VLAN |
| IPTV 组播 VLAN | 机顶盒所接 LAN 口的绑定/IGMP 配置；查不到可先只做单播直通 |

- 普通用户账号（`useradmin`）看不到 VLAN 时，用超级管理员登录：中国移动 `CMCCAdmin`、电信 `telecomadmin`、联通 `CUAdmin`，密码按型号网上可查或问装维师傅
- 支持备份的光猫可直接导出配置文件，xml 中的 `VLANID` 字段最全
- 原光猫已归还/查不到时：打运营商客服或报装维上门确认

### 第二步：PPPoE 拨号（上网）

```bash
WAN_VID=101    # ← 替换为原光猫查到的上网 VLAN

# WAN VLAN 子接口
uci -q delete network.pon0_$WAN_VID
uci set network.pon0_$WAN_VID=device
uci set network.pon0_$WAN_VID.type='8021q'
uci set network.pon0_$WAN_VID.ifname='pon0'
uci set network.pon0_$WAN_VID.vid=$WAN_VID
uci set network.pon0_$WAN_VID.name=pon0.$WAN_VID

# PPPoE WAN 接口
uci -q delete network.wan
uci set network.wan=interface
uci set network.wan.device=pon0.$WAN_VID
uci set network.wan.proto='pppoe'
uci set network.wan.username='<宽带账号>'
uci set network.wan.password='<宽带密码>'
uci set network.wan.norelease='1'   # 断电/重启时不向运营商发送主动下线报文，重连更快

uci commit network && /etc/init.d/network restart
```

> 当地上网不带 VLAN（原光猫 WAN 无 VLAN ID）时，跳过子接口这步，直接 `uci set network.wan.device='pon0'`。

验证：

```bash
ubus call network.interface.wan status   # "up": true 且拿到 IPv4 地址
logread | grep pppd                      # PPP 会话建立日志
```

> 拨不上号但 PON 已 O5：多为 OLT 侧业务未开通或 VLAN 填错，核对原光猫参数后再试。

### 第三步：IPTV 直通（LAN 口自定义）

方案：把一个空闲 LAN 口从 `br-lan` 拆出，与 PON 侧 IPTV VLAN 子接口桥成 `br-iptv` 二层直通——机顶盒自己完成认证与点播，路由器不参与，其余 LAN 口正常上网。开头三个变量按你的实际情况改，**IPTV 专用 LAN 口任选**：

```bash
IPTV_VID_U=102     # ← 替换为原光猫查到的 IPTV 单播 VLAN
IPTV_VID_M=3900    # ← 替换为 IPTV 组播 VLAN（查不到见下方说明）
IPTV_PORT=lan2     # ← IPTV 专用口，可自定义为 lan3 / lan4 等任意空闲口

# 1. 从 br-lan 移除该口（br-lan 为第一个 device 段）
uci del_list network.@device[0].ports=$IPTV_PORT

# 2. IPTV VLAN 子接口
for vid in $IPTV_VID_U $IPTV_VID_M; do
  uci -q delete network.pon0_$vid
  uci set network.pon0_$vid=device
  uci set network.pon0_$vid.type='8021q'
  uci set network.pon0_$vid.ifname='pon0'
  uci set network.pon0_$vid.vid=$vid
  uci set network.pon0_$vid.name=pon0.$vid
done

# 3. br-iptv 桥
uci -q delete network.br_iptv
uci set network.br_iptv=device
uci set network.br_iptv.type='bridge'
uci set network.br_iptv.name='br-iptv'
uci add_list network.br_iptv.ports=$IPTV_PORT
uci add_list network.br_iptv.ports=pon0.$IPTV_VID_U
uci add_list network.br_iptv.ports=pon0.$IPTV_VID_M

# 4. iptv 接口（二层桥，无需 IP）
uci -q delete network.iptv
uci set network.iptv=interface
uci set network.iptv.device='br-iptv'
uci set network.iptv.proto='none'

uci commit network

# 5. 防火墙 lan 区域放行 iptv，避免整桥被隔离
uci add_list firewall.@zone[0].network='iptv'
uci commit firewall

/etc/init.d/network restart && /etc/init.d/firewall restart
```

也可在 LuCI「网络 → 接口 → 设备」页完成同样操作。验证：

```bash
ip -o link show master br-iptv    # 专用口与两个 VLAN 子接口都在桥里
ip link show br-iptv              # 光纤在位 + 机顶盒接上后变为 state UP
```

注意事项：

- **⚠️ 不要把当前 SSH/管理所在的网口划入 `br-iptv`**：该桥无 DHCP、无 IP，电脑所在口一旦划入会立即失联，只能换口恢复
- 组播 VLAN 查不到时，先去掉 `pon0.$IPTV_VID_M` 相关两行只直通单播——直播可用，点播/回看可能受限，查到后补上即可
- 未插光纤时 `pon0` 无载波，`br-iptv` 显示 DOWN 属正常，光路起来后自动 UP
- 如需在路由器侧收看电视（非机顶盒直通），可另配 `omcproxy`（固件已内置）做 IGMP 代理

## CI 工作流

| 工作流 | 触发 | 作用 |
|---|---|---|
| `Build Firmware Release` | main 推送 / `v*` tag / 手动 | 单 job 一次编译全部 8 个设备并发布 Release |
| `Sync Upstream` | 每天北京时间 03:00 / 手动 | 先把上游 crysister master 合入 main（工作流与自定义 feed 冲突自动按本仓库版本保留，其余冲突中止并报错），**推送成功后自动 dispatch Build Firmware Release**；随后把 main 合并进 dev（保留 dev 的极简工作流、feed 取上游基线，其余冲突中止并报错）并推送，**推送成功后同样自动 dispatch Build Dev Firmware**（两分支构建并行） |
| `Build Dev Firmware`（dev 分支） | dev 推送 / `v*` tag / 手动触发 / 上游同步后 main 构建成功自动 dispatch | 全部 8 设备极简版固件，发布 `Dev <日期>` |

构建环境要点（`.github/workflows/release.yml`）：

- runner 固定 `ubuntu-24.04`，安装 `clang-18 / lld-18 / llvm-18`
  （wfo / pe-offload 固件的 Makefile 优先选用带版本号工具，避免新版 lld 布局差异导致链接失败）
- rustup + `aarch64-unknown-linux-musl` target（pon-omcid、openwrt-fttr、usque）；
  rust host 编译将 `llvm.download-ci-llvm` 关闭为源码编译（rust-lang ci-artifacts 对锁定版本 404）
- **动态内容寻址缓存（v4：随内容更新、随用随编译、滚动最新快照）**（GitHub Actions 单仓库缓存配额 10GB）：
  | 缓存 | 内容 | key 策略 |
  |---|---|---|
  | `toolchain` | GCC/binutils 交叉工具链（`staging_dir/toolchain-*`、`build_dir/toolchain-*`） | 动态 key `toolchain-rtl9617c-v4-<tc_fp>`，`tc_fp = sha256(FW_FP + toolchain/** 内容)`：内容不变精确命中直接跳过；变化则精确 miss → 清掉 toolchain 层冷编并保存新 key |
  | `host` | 宿主工具（`staging_dir/host`、`staging_dir/hostpkg`、`build_dir/host`、`build_dir/hostpkg`） | 动态 key `host-rtl9617c-v4-<host_fp>`，`host_fp = sha256(FW_FP + tools/** 内容)`：`tools/*` 变化 → 新 key 落新快照；还原旧前缀快照后 OpenWrt 按 `.prepared<PKG_FILES_MD5>` 哈希只重编变化的包，其余包刷新构建戳后跳过（v4 补上 `build_dir/hostpkg` 并刷新其戳，消除实测每次重编 ~18 个 hostpkg 包的开销） |
  | `fwprobe` | 框架指纹探针（`.ci-meta/fw_fp`，记录上次成功构建的 FW_FP） | `fwprobe-rtl9617c-v4-<fw_fp>`：与当前不一致即判定构建框架变化 → 清掉 host + toolchain 冷编 |
  | `ccache` | C/C++ 编译中间产物（`.ccache`；需 `CONFIG_DEVEL=y` 保留 `CONFIG_CCACHE=y`，`CCACHE_COMPILERCHECK='%compiler% -v'`） | 滚动快照 `ccache-rtl9617c-v4-<run_id>`：恢复最新 v4 快照，成功后始终保存本轮新快照 |
  | `gobuild` | Go 构建缓存（`tmp/go-build`） | 滚动快照 `gobuild-rtl9617c-v4-<run_id>` |
  | `gomod` | Go 模块下载缓存（`dl/go-mod-cache`） | 滚动快照 `gomod-rtl9617c-v4-<run_id>` |
  - **仅 main 写缓存**：restore 对所有 ref 只读；save 仅在 `refs/heads/main` 且编译成功后执行（`actions/cache/restore@v5` + `actions/cache/save@v5` 分离），tag/手动构建不写副本、不占配额
  - **动态更新、不再手动升 key**：`FW_FP` 覆盖顶层 `Makefile`、`rules.mk`、全部 `include/**`（`*.mk`、site、shell.sh 等）、`scripts/config/**`、`config/Config-{build,devel,kernel}.in`、`scripts/config.{guess,sub,rpath}`、`scripts/timestamp.pl`；指纹一变自动换新 key、自动保存新快照
  - **滚动快照（ccache/Go）**：编译产物每次构建都会演进，key 带 `run_id` 保证必为未命中 → 成功后无条件上传最新快照，`Prune old cache entries` 只保留最新 1 份（本轮保存失败时跳过不删上一份），避免“周 key 精确命中后不保存”导致缓存冻结
  - **分层失效（随用随编译）**：框架变 → host + toolchain 冷编；仅 `toolchain/` 变 → 仅 toolchain 冷编；仅 `tools/` 变 → 保留旧 host 缓存按包级哈希增量重编变化包；全未变 → tools/toolchain/host 整段跳过
  - **旧快照清理**：`Prune old cache entries` 调 GitHub REST API：静态层（toolchain/host/fwprobe）保留最新 2 份，滚动层（ccache/gobuild/gomod）保留最新 1 份，同时删除所有历史 sha / v1~v3 旧 key；旧条目仍由 7 天未访问过期兜底
  - `Cache size diagnostics` 步骤在编译成功后打印 `.ccache`、`tmp/go-build`、`dl`、`bin`、`build_dir/*`、`staging_dir/*` 与 target 层各目录的 `du -sh`（仅日志），用于下一轮决定 target/内核层缓存取舍
  - 暂不缓存整体 `pkgbuild`（旧方案实测压缩后 16.1GB，远超 10GB 配额）：需按 `du` 实测结果做有上限的分层（如 staging + 内核/mac80211 构建树）
  - **源码时间戳统一 + 构建戳刷新**：Checkout 每次给文件打当次 mtime，而 `.prepared` 戳文件名含包目录 路径+mtime 哈希（`PKG_FILES_MD5`）、`timestamp.pl` 也比对源码 mtime；不处理则每次哈希都变、缓存里的戳全部失效，tools/toolchain 只能重编。两个工作流在 feeds 后把工作树每个文件的 mtime 改为由文件内容 md5 派生的确定时间（2000~2002，恒早于缓存戳；内容不变则跨运行/跨分支时间一致，内容一改时间必变从而只重编该包；跳过 `.git`、`build_dir/staging_dir/bin/tmp/dl/.ccache/logs`），还原缓存后按 prepared → configured → built → installed 逐层 touch 戳文件（每层间隔 1s），使同内容跨运行/跨分支哈希一致、戳恒新于源码，命中后 tools/toolchain/host 整段跳过。框架指纹 `.ci-meta/fw_fp` 仅在 main 编译成功后写入，失败不会提前落盘新指纹
  - 首次切换 v4（或指纹变化）会冷编一次 host + toolchain，之后同内容零重编
- **dev 只读复用 main 缓存**：dev 用同一套指纹计算得到与 main 相同的动态 key，以 `actions/cache/restore@v5` 精确/前缀还原 `ccache`（滚动快照最新 v4 一份）、`toolchain`、`host`（只读不写，不保存 dev 副本，省配额）；不读取 `pkgbuild` 与 Go 缓存（dev 无 Go 包）
- 编译失败自动上传 `buildlogs` artifact 供排查

## dev 分支（极简版固件）

`dev` 分支产出 **极简版固件**：面向全部 8 个设备的轻量发布，与 main 标准版的差异：

- **全部 8 个设备**（与标准版同样的多设备单次编译），包集精简：LuCI（简体中文）+ Argon 主题，仅额外添加 `tcpdump`；不含 PassWall2 / mosDNS / AdGuard Home / smartdns / Usque / WireGuard，也不含猫点饭主题与家庭网络仪表盘（极简版无 Go 组件，构建更快、体积更小）
- 源码树与 main 保持同步（每日 03:00 的 `Sync Upstream` 在 main 合完上游后自动把 main 合并进 dev；也可在 dev 分支手动触发 `Sync Upstream` 立即合并 main）；`feeds.conf.default` 仅使用上游基线 feed（`;main` 实时跟踪上游修复，无自定义 feed）
- 缓存不单独保存：构建时只读复用 main 的 `ccache`（最新滚动快照）/ `toolchain` / `host` 缓存（`actions/cache/restore@v5`），不占用额外仓库配额
- 每日 03:00 上游同步合入 main 并推送后，同步推送 dev 并直接 dispatch 触发 dev 构建（`commit_note=sync-upstream`，与 main 构建并行，dev 只读复用 main 已有缓存）；dev 推送即构建（与 main 一致），也支持 `v*` tag 与手动触发，Actions 页 Run workflow 时可传 `commit_note` 标注任务名；默认发布 `Dev <日期>` 极简版 Release，也可选 `upload_release=false` 仅验证

## 本地构建

依赖与上游一致（Debian 11+ / Ubuntu 24.04，约 25 GB 磁盘）：

```bash
./scripts/feeds update -a && ./scripts/feeds install -a
cat > .config <<EOF
CONFIG_TARGET_rtl9617c=y
CONFIG_TARGET_rtl9617c_generic=y
# 多设备模式（不开此开关时设备选择为单选）
CONFIG_TARGET_MULTI_PROFILE=y
CONFIG_TARGET_DEVICE_rtl9617c_generic_DEVICE_<设备profile>=y
EOF
make defconfig
make -j$(nproc)
```

> 注意：多设备同编需同时设置 `CONFIG_TARGET_MULTI_PROFILE=y` 与
> `CONFIG_TARGET_DEVICE_*` 前缀的符号；`CONFIG_TARGET_*_DEVICE_*`（无 `DEVICE_` 中缀）
> 是 "Target Profile" choice 内的单选成员，与之互斥。

设备 profile 见 `target/linux/rtl9617c/image/Makefile`。输出位于
`bin/targets/rtl9617c/generic/`。完整构建环境配置参考
[上游 README](https://github.com/crysister/rtl9617c-immortalwrt#development)。

## 许可

与上游一致，遵循各组件原始许可（GPL-2.0-only 为主）。
