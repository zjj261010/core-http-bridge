# 真机接入 · WireGuard 现场验证包说明

**用途**:内网麒麟宿主上已有平台部署时,一个包带齐 WireGuard 真机接入(P2 现场验证)所需的
代码升级与两端装件。不新装平台、不重建环境,升级 + 装件 + 按说明验证即完成。

**定稿口径**(《真机接入方案-Windows-定稿》):WireGuard 主用、每真机独立接口、**只接入不接管
——引擎零真机控制**(不 SSH / 不探测 / 不配置真机 / 无真机终端),真机侧配置全人工。

## 一、包内容与校验

| 成员 | 说明 |
|:--|:--|
| `现场验证说明.md` | 本文件 |
| `core-bridge-full-<锚>-<日期>.tar.gz` | 纯代码全量覆盖包(含 install.sh / 升级说明 / wheels 哈希锁) |
| `wireguard-备件-20261224/` | 宿主 wireguard-tools RPM + Win 客户端 MSI + 装件说明 + 装件哈希 |

整包逐成员 SHA256 见包根 `SHA256SUMS.txt`(`sha256sum -c SHA256SUMS.txt` 全数 OK)。
MSI 无法在交付机上核验官方哈希——严格核验须能出网的机器比对
`download.wireguard.com/windows-client/` 公布值(详见备件目录 README)。

## 二、前提(内网已核查闭环)

- 接入交换机 IP-MAC 绑定 → 路由/借道不可用,**只有 overlay 隧道可行**(即本包形态)
- UDP 51820 双向实测通;Win7 满足旧版客户端安装条件(SP1 + .NET 4.6.2+ + KB4474419/4490628)
- 麒麟宿主核查清单项全过(ip_forward、wireguard 内核模块等;本包装的是用户态 `wg` 命令)

## 三、步骤(顺序执行)

### 1) 宿主升级平台代码
```bash
tar xzf core-bridge-full-<锚>-<日期>.tar.gz
cd bridge-v1.3-<锚> && ./install.sh      # 升级模式:自动备份可回滚;细节见包内 升级说明.md
systemctl restart core-bridge             # install.sh 有说明;改了后端 Python 需重启
```
本包锚的升级说明含 WireGuard 承载全部功能与三个复检修复(allowed-ips 源地址过滤 /
身份片分离防混布互踩 / 同批次序),升级即全部生效。

### 2) 宿主装 wireguard-tools(内网只有 yum)
```bash
yum localinstall -y --nogpgcheck wireguard-备件-20261224/wireguard-tools-1.0.20210914-1.el8.x86_64.rpm
wg --version                                        # 装出 /usr/bin/wg
ip link add wg-test type wireguard && ip link del wg-test   # 内核态 OK
```
`--nogpgcheck`:离线机未导入 EPEL GPG key;包完整性用备件目录 SHA256SUMS-wireguard.txt 比对。

### 3) 平台侧声明并部署
- 拓扑:交换机 + 至少一个节点,真机声明(mode=tunnel / **transport=wireguard** /
  os=windows-7 或 windows-10 / 真机内网地址 / 接入交换机)
- 部署 → 真机面板出现「已接入」→「下载客户端 conf」,得到 `<真机名>-wgN.conf`

### 4) Win 真机侧(全人工,平台不登录真机)
- 装 `wireguard-amd64-0.5.3.msi`(0.5.3 是支持 Win7 的最后版本,Win10/11 亦可用)
- WireGuard 客户端「导入隧道」→ 选下载的 conf → 激活(PersistentKeepalive=25 自动握手)

### 5) 验证清单
| 检查 | 期望 |
|:--|:--|
| 真机面板 | 「已接入,真机可达」+「最后握手 N 秒前」(握手比 ping 可靠) |
| 拓扑内节点 ping 真机内网地址 | 通(回程路由部署时已自动下发) |
| 节点访问真机真实地址 | 通(allowed-ips 已含真机地址 /32) |
| 真机访问节点(如 curl 节点 Web) | 通(客户端 AllowedIPs 含转发网段) |
| 🩺 预检 | READY(validate 命令与 manifest 端口全过) |
| 审计页 | 「下载真机客户端 conf」留痕(conf 含私钥,下载必审计) |

## 四、排障速查

| 现象 | 指向 |
|:--|:--|
| 面板无「最后握手」值 | 客户端未连上:查 Win 侧 conf 是否导入/激活、宿主 UDP 51820 是否被拦 |
| 有握手但「不可达」 | 客户端防火墙拦 ICMP(握手正常即可继续验证业务面) |
| 节点能 ping 真机真实地址但 TCP 不通 | 确认宿主包为含 allowed-ips 修复的锚(本包即含) |
| conf 下载 404 | 「该部署下没有此名的 wireguard 真机(或接入未成功/不是 wireguard 承载)」——核对真机名与 transport |
| 混布 Linux(ssh 承载)+ Windows(wg 承载)真机 | 锚已含身份/片分离修复,混布各得各的 /30 与路由表;同一台真机只写一处 |

## 五、边界与回滚

- 引擎零真机控制:平台不 SSH / 不探测 / 不配置真机,无真机终端;真机侧一切配置人工
- 宿主侧资源随会话停止/删除自动回收(wg 接口、veth、放行规则、策略路由),密钥与序号持久
  ——同一台真机跨部署永远同一接口/端口//30,conf 无需重发
- 平台升级回滚:install.sh 升级模式自动备份;wg 备件卸载无副作用(平台不依赖时 `yum remove wireguard-tools`)
