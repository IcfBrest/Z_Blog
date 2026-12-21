# Halo 部署手册

本目录是一套可复现的 Halo + PostgreSQL 编排定义：本地与线上共用同一份基础定义，环境差异全部收敛到 `.env` 与生产叠加层，避免"本地能跑、线上跑不起来"。

## 目录结构

```text
deploy/
├── docker-compose.yml       # 基础编排：halo + halodb，本地与线上共用
├── docker-compose.prod.yml  # 生产叠加层：追加 Caddy 反向代理与 443
├── .env.example             # 变量模板，复制为 .env 后按需修改
├── caddy/Caddyfile          # 反向代理与自动证书配置
├── backup/backup.sh         # 每日备份：数据库转储 + 附件打包
├── verify/
│   ├── static-check.sh      # 静态校验，不依赖 Docker 守护进程
│   └── boot-test.sh         # 启动级验证，真实拉起服务并验证数据落盘
└── data/                    # 运行时数据（已被 .gitignore 排除）
    └── halo2/               # Halo 工作目录：附件、配置、插件
```

PostgreSQL 的数据**不在** `deploy/data/` 里，而是放在命名卷 `sg-blog-halodb-data`（原因见「数据目录」）。

## 前置条件

- Docker Engine 24+ 与 Docker Compose v2（`docker compose version` 可验证）。
- 本地端口 `8090` 未被占用；线上还需要 `80` 与 `443`。
- 首次启动需拉取 `registry.fit2cloud.com/halo/halo:2.27.0` 与 `postgres:15`，约数百 MB。
- 若该镜像库在本机拉取缓慢或停滞，可在 `.env` 里把 `HALO_IMAGE` 换成 Docker Hub 的 `halohub/halo:2.27.0`。两者同源同摘要，只是镜像库不同；`.env` 不入库，属于本机设置。

## 首次启动

```bash
cp deploy/.env.example deploy/.env
# 编辑 deploy/.env，至少把 POSTGRES_PASSWORD 改成强密码
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d
```

首次启动会初始化数据库并创建 Halo 的工作目录，通常需要 30～60 秒。等待就绪：

```bash
curl -f http://localhost:8090/actuator/health/readiness
```

返回 `{"status":"UP"}` 即表示站点已就绪。也可以直接用仓库里的启动级验证脚本代劳（会顺带验证数据落盘）：

```bash
bash deploy/verify/boot-test.sh
```

## 进入 Console

浏览器打开 <http://localhost:8090>，首次访问会引导创建管理员账号。创建完成后进入 Console：<http://localhost:8090/console>。

> 首次创建的管理员账号只存在于数据库里（命名卷 `sg-blog-halodb-data`，见「数据目录」）。删掉这个卷等于丢掉整站，请勿在未备份时执行。

## 查看日志

```bash
docker compose -f deploy/docker-compose.yml --env-file deploy/.env logs -f halo
docker compose -f deploy/docker-compose.yml --env-file deploy/.env logs -f halodb
```

只看最近若干行（排障时更常用）：

```bash
docker compose -f deploy/docker-compose.yml --env-file deploy/.env logs --tail 100 halo
```

## 停止服务

```bash
# 停止并移除容器，数据目录保持不动
docker compose -f deploy/docker-compose.yml --env-file deploy/.env down

# 仅重启 Halo（改了 .env 里的镜像版本后这样最省事）
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d halo
```

`down` 不会删除 `deploy/data/`，也不会删除数据库命名卷 `sg-blog-halodb-data`。若要彻底重置本地环境，需同时删除两者（见「数据目录」）——这是不可恢复操作，务必先备份。

## 数据目录

持久化数据分两处存放，性质不同：

| 位置 | 容器内路径 | 内容 | 存放方式 |
| --- | --- | --- | --- |
| 命名卷 `sg-blog-halodb-data` | `/var/lib/postgresql/data` | 文章、用户、配置 | Docker 命名卷 |
| `deploy/data/halo2/` | `/root/.halo2` | 上传的附件、插件、Halo 本地配置 | 绑定挂载 |
| `deploy/data/artalk/` | `/data` | 评论数据库 `artalk.db` 与 `artalk.yml` | 绑定挂载 |

**数据库为什么用命名卷**：PostgreSQL 的 `initdb` 会把数据目录 `chmod` 成 `0700`，而 Windows 上的绑定挂载（DrvFs）不支持 `chmod`，容器会以下面的错误无限重启：

```text
initdb: error: could not change permissions of directory
  "/var/lib/postgresql/data": Operation not permitted
```

命名卷位于 WSL2 的 ext4 上，权限语义与 Linux 服务器一致，因此本地与线上可以共用同一份定义。数据库的备份与迁移本来就走 `pg_dump` / `pg_restore`（见「备份与恢复演练」），不依赖目录拷贝，所以命名卷不会增加运维步骤。

```bash
docker volume inspect sg-blog-halodb-data     # 查看卷的挂载点与元信息
docker volume rm sg-blog-halodb-data          # 彻底删除数据库（不可恢复，先备份）
```

`deploy/data/halo2/` 是绑定挂载，`docker compose down` 后仍在，整目录 `rsync` 即可完成附件迁移。`deploy/data/artalk/` 同理。

## 评论（Artalk）

评论后端是 [Artalk](https://artalk.js.org/)：Go 写的单文件服务，默认用 SQLite，因此不需要额外的数据库容器，2C2G 上内存占用很小。编排里的 `artalk` 服务只绑定回环地址：

| 地址 | 用途 |
| --- | --- |
| `http://localhost:23366` | 直接访问 Artalk（本地调试、探活） |
| `https://<你的域名>/artalk/` | 线上入口，由 Caddy 剥掉 `/artalk` 前缀后转发 |

> 本地评论后台为 [Artalk 控制中心](http://localhost:23366/sidebar/)。使用默认端口时，主题会在本地预览时直连 23366，在线上使用同域名的 `/artalk`。

### 首次使用：创建管理员并新建站点

1. 首次启动后在仓库根目录执行 `docker compose -f deploy/docker-compose.yml exec artalk artalk admin`，按提示创建独立的评论管理员，再登录控制中心。已有管理员时直接登录。详见 [Artalk 管理员文档](https://artalk.js.org/zh/guide/backend/multi-site.html)。
2. 在后台「站点」核对默认站点，缺失时再创建。名称须与主题的「评论站点名」一致，URL 填站点对外地址（本地 `http://localhost:8090`，线上 `https://<你的域名>`）。
3. 打开 Halo Console → 外观 → 主题 → 世界线观测站 → 设置 → **集成**，填写：
   - 默认端口下评论服务地址留空，自定义端口时填写完整服务地址。
   - 评论站点名：与第 2 步的名称一致。
4. 评论是否真的显示还取决于两处：文章/页面自身的「允许评论」开关（Halo 内容设置），以及主题设置里的「启用评论」。

> Artalk 前端**没有 siteKey 这个概念**：`dist/Artalk.js` 的初始化参数里只有 `site`（站点名），评论按站点名归属。所以名字对不上时评论会落到「默认站点」，而不是报错。

### 常用命令

```bash
docker compose -f deploy/docker-compose.yml logs -f artalk      # 看日志
docker compose -f deploy/docker-compose.yml restart artalk      # 重启
curl -s http://localhost:23366/api/v2/conf | head -c 200        # 探活（返回 frontend_conf JSON）
```

### 升级与备份

- 升级只改 `.env` 里的 `ARTALK_IMAGE`（当前固定 `artalk/artalk-go:2.10.0`），再 `docker compose up -d artalk`。
- 评论数据在 `deploy/data/artalk/artalk.db`，每日备份脚本会把它和 Halo 附件一起打包（见「备份与恢复演练」）。
- 端口冲突时改 `.env` 里的 `ARTALK_SERVER_PORT`，线上入口不受影响（Caddy 走容器网络）。

## 访问统计（umami）

统计为可选服务。已有本机 Halo 预览时，从仓库根目录只启动下列服务，保留开发挂载。首次使用前，在 `deploy/.env` 中给 `UMAMI_DB_PASSWORD`、`UMAMI_APP_SECRET`、`UMAMI_TWO_FACTOR_KEY` 各填一份独立随机值，可分别用 `openssl rand -hex 32` 生成。保管好密钥，保留卷时勿直接改库密码。

```bash
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.analytics.yml -f deploy/verify/analytics-edge.yml --env-file deploy/.env up -d --wait umami analytics-edge
```

1. 打开 [本机后台](http://localhost:3000/)。新建空库首次用 `admin` / `umami` 登录并立即改密，已有站点使用已设置的密码。在「设置 → 网站」为当前环境创建独立站点（本机域名 `localhost`），复制 Website ID。
2. 在 Halo 主题「设置 → 集成」填入统计站点 ID，脚本地址保留 `/umami/script.js`。用 [本机反代入口](http://localhost:8091/) 检查同源采集。直连 8090 时默认走本机 3000，若调整 `UMAMI_PORT`，建议使用反代入口。
3. 启用后在 `deploy/.env` 设 `BACKUP_UMAMI=1`。统计库使用 PostgreSQL 命名卷 `sg-blog-umami-data`，每个备份批次都应含 `umami.dump`。停用时先清空主题站点 ID 并刷新，确认无采集请求后再停止服务。保留统计库时继续对它备份。

**回归检查**　`python -B deploy/verify/analytics.py` 检查本机主题配置、健康探针、脚本和后台路径隔离。未配置 ID 时用 `--disabled`。

检查报表时，在 Git 忽略的 `deploy/.umami-local.json` 中配置 `username`、`password`、`websiteId` 三个字符串，仅限本机演练。先从不同主机名的测试页点击链接进入博客，分别切到 α 和 β。再用另一设备或不同浏览器访问另一页面，确保有两次独立会话。执行 `python -B deploy/verify/analytics.py --reports` 检查近 24 小时的报表，可传 `--since-ms` 限定本轮开始时间。无须将凭据写入主题。

**生产部署**　使用基础、生产和统计三个文件，不加载本地测试入口。先为生产生成独立密钥，按下文完成域名配置。

```bash
python3 -B deploy/production.py check --analytics
# 首次部署先按下文完成 bootstrap --analytics 和管理账号设置
python3 -B deploy/production.py up --analytics
```

如 Caddy 已在运行，更新配置后执行同一编排下的 `exec caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile`。管理后台仅绑定回环端口，远程管理可用 `ssh -N -L 13000:127.0.0.1:3000 user@server` 后访问 `http://127.0.0.1:13000/`。生产使用独立站点 ID，按正式域名复验。

Umami 3.4.0 官方镜像从根路径提供服务，[BASE_PATH](https://docs.umami.is/docs/environment-variables#base_path) 在构建时生效。Caddy 仅把 `/umami/script.js` 和 `/umami/api/send` 剥掉前缀后转发，其他统计路径返回 404。浏览器应看到脚本与采集返回成功，后台有对应页面、来源、设备和切换事件。统计故障时单独检查 `umami`、`umami-db`，可先清空站点 ID，保障阅读。

## 静态校验

不依赖 Docker 守护进程，clone 后即可运行：

```bash
bash deploy/verify/static-check.sh            # 基础编排 + 必备文件
bash deploy/verify/static-check.sh --vars     # 环境变量注入与替换
bash deploy/verify/static-check.sh --eol      # 脚本换行符与 git 属性
bash deploy/verify/static-check.sh --docs     # 本手册章节完整性
bash deploy/verify/static-check.sh --artalk   # 评论后端（Artalk）接入
bash deploy/verify/static-check.sh --all      # 以上全部（含生产叠加层）
```

提交前建议至少跑一次 `--all`。

---

# 线上部署

线上与本地共用 `docker-compose.yml`，差异只体现在生产叠加层与 `.env`，因此不存在"两份配置各自漂移"的问题。

## 服务器部署

**前置准备**

- 一台 2C2G 及以上的云服务器，Ubuntu 22.04 / Debian 12。
- 安装 Docker Engine 与 Compose 插件，并确认 `docker compose version` 可用。
- 安全组只放行 `22`（限管理 IP）、`80`、`443`；**不要**放行 `8090`。

**部署步骤**

```bash
# 1. 获取代码
git clone <你的仓库地址> /srv/zql-blog && cd /srv/zql-blog

# 2. 新主机生成变量文件，保留已有文件
umask 077
test -f deploy/.env || cp deploy/.env.example deploy/.env
vi deploy/.env

# 3. 上线前先做静态校验（此时无需 DNS 已生效）
bash deploy/verify/static-check.sh --all

# 4. Python 3.12+，启用统计时三条命令均加 --analytics
python3 -B deploy/production.py check
python3 -B deploy/production.py bootstrap
# 先经 SSH 隧道完成初始化、内容和账号设置，核对域名后再执行
python3 -B deploy/production.py up
```

`.env` 里与线上相关的三项：

| 变量 | 线上取值 | 说明 |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | 强随机密码 | 只在数据库**首次初始化**时生效，见「故障排查」 |
| `DOMAIN` | 例如 `blog.yourdomain.com` | Caddy 据此申请证书 |
| `HALO_EXTERNAL_URL` | `https://blog.yourdomain.com` | Halo 生成链接与 RSS 时使用，必须带 `https://` |

生产入口 [production.py](production.py) 检查 Compose 最终渲染结果，包含环境变量覆盖。禁止示例域名、非 HTTPS 或不同源地址、开发模板挂载、关闭模板缓存、暴露后端端口及数据库共用卷。数据库密码至少 16 字符，统计密钥至少 32 字符，四项分别用 `openssl rand -hex 32` 生成。Umami 数据库密码用于拼接 URL，只接受字母、数字和 `._~-`。预检不输出渲染内容。直接运行 Compose 会跳过这些检查。

1. `check` 仅渲染和校验，无需启动容器或解析 DNS。生产使用独立目录、数据和凭据。运行前检查 shell 同名变量是否覆盖了文件。
2. `bootstrap` 启动数据库、Halo、评论以及选配统计，不启动 Caddy，也不会关闭既有入口。首次部署时从本机用 `ssh -N -L 18090:127.0.0.1:8090 -L 13366:127.0.0.1:23366 user@server` 转发，访问 `http://localhost:18090/system/setup`，填正式外部 URL。完成站长账号、强密码、双因素认证和恢复方式核对。创建独立 Artalk 管理员，核对评论站点名称和 URL。统计启用时按上文修改 Umami 初始密码，创建生产站点。不要导入开发库。
3. `up` 重新执行预检，等待 Halo 健康并确认初始化入口已关闭，再启动 Caddy。随后独立启动评论和可选统计。若可选服务启动失败，命令返回非零，已启动的主站继续运行。已有容器不会因 `bootstrap` 自动变成私有。首次上线应在服务器入口仍限制访问时完成验收。
4. 升级前备份并记录镜像和主题版本，修改对应镜像配置后重新运行以下命令。若改变 Caddyfile，另行重载 Caddy。

```bash
python3 -B deploy/production.py up  # 启用统计时追加 --analytics
```

**Caddy 配置校验**（不需要在服务器上装 caddy）：

```bash
docker run --rm -e DOMAIN="${DOMAIN:-blog.example.com}" \
  -v "$PWD/deploy/caddy:/etc/caddy:ro" caddy:2-alpine \
  caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
```

> `-e DOMAIN=...` 不能省略：Caddyfile 用 `{$DOMAIN:...}` 读取域名，若变量缺失会退化成默认值；带默认值是为了让独立校验也能通过，线上始终由 compose 注入真实域名。

### 外部可用性监控

Caddy 容器内用 `127.0.0.1:9080/ready` 将请求反代到 Halo 就绪接口，端口不发布。外部使用 [monitor.py](monitor.py) 检查 HTTP 首跳、HTTPS 证书、首页、指定公开文章及 Artalk 配置。示例命令在独立监控机运行，替换为实际域名和一篇长期公开的普通文章。

```bash
python3 -B deploy/monitor.py https://blog.example.com/archives/first-mail
```

使用 [systemd 模板](monitoring/) 时，将监控脚本放在监控机的 `/srv/zql-blog/deploy/monitor.py`，允许服务读取。将 `monitor.env.example` 复制为 `/etc/sg-blog/monitor.env`，设为 root 所有、权限 0600，填写正式文章地址和能接收 JSON `{"text":"…"}` 的 HTTPS Webhook。复制 service、timer 到 `/etc/systemd/system/`。检查后运行 `systemctl daemon-reload` 和 `systemctl enable --now sg-blog-monitor.timer`，再用 `systemctl start sg-blog-monitor.service` 主动测一次。通过 `journalctl -u sg-blog-monitor.service` 查看结果。

模板每轮结束约两分钟后再次检查。首次健康不通知，异常、异常范围改变和恢复时分别通知。持续故障保持非零退出码，不重复通知。接收端非 2xx 或连接失败时不更新已送达状态，下一轮仍有异常或恢复待报时重试。上线前模拟故障并确认真实渠道收到通知。监控机与被测站同机时无法发现整机断电。监控服务不需要 Docker 权限。

本机可先按 [M5.3](../docs/M5.3.md) 在临时项目模拟，不修改生产证书或定时任务。

## 域名与备案

1. **域名解析**：在域名服务商处添加 A 记录，指向服务器公网 IP。`dig +short blog.yourdomain.com` 能返回该 IP 即生效。
2. **ICP 备案**：使用中国大陆节点的服务器必须先完成 ICP 备案（通常 1～3 周）。备案期间可先用香港或海外节点跑通流程，之后再迁移——站点状态就是附件目录 `deploy/data/halo2/` 与数据库卷，迁移时 `rsync` 附件、用 `pg_dump` + `psql` 搬数据库、带上 `.env` 再 `up -d` 即可。
3. **备案与内容一致性**：备案主体、站点名称需与实际内容一致，个人博客按"个人"类型备案即可。
4. **证书申请时机**：Caddy 通过 ACME 自动申请证书，要求 `80`/`443` 已放行**且** DNS 已解析到本机。DNS 未生效就启动 Caddy 会导致反复失败，可能触发 Let's Encrypt 速率限制（每周每域名 5 次失败上限），因此建议解析生效后再启动生产叠加层。
5. **公安备案**：部分省份要求 ICP 备案通过后再做公安联网备案，以当地要求为准。

## 备份与恢复演练

从仓库根目录执行。需要 Docker Compose v2 和 Python 3.12+（含 sqlite3）。Windows 可以用 `python -B deploy/backup/backup.py` 代替 `bash deploy/backup/backup.sh`，后面的参数不变。运行账号需能访问 Docker 和站点数据。仅在信任的主机上执行，备份可能含账号信息、Halo 密钥和 Artalk 配置，限制目录权限，禁止公开分享。

### 创建与核对

```bash
bash deploy/backup/backup.sh --dry-run
bash deploy/backup/backup.sh create --no-upload
# 用输出末尾的批次名替换下行示例
batch=20261218T121731Z-4bd700f5
bash deploy/backup/backup.sh verify --batch "$batch"
bash deploy/backup/backup.sh check --no-upload --max-hours 20
```

默认输出为 `deploy/backup/out/<UTC时间>-<随机值>/`，可用 `--out` 覆盖。每批包含以下文件。

- `halo.dump` 与按需生成的 `umami.dump` 使用 PostgreSQL 自定义格式。创建时执行 `pg_restore --list`。检测到统计容器时自动纳入，正式启用统计后应在 `deploy/.env` 设置 `BACKUP_UMAMI=1`，统计库消失也会报错。
- `site.tar.gz` 包括 Halo 主题、插件、附件、密钥，以及 Artalk 配置、上传文件和一致性快照。跳过日志、索引、历史备份和 SQLite 临时文件。评论库使用 [SQLite Online Backup](https://sqlite.org/backup.html) 后执行完整性检查。各组件独立快照，尽量避开发布或批量写入时段。
- `manifest.json` 记录组件镜像、插件、记录数和 SHA-256。上传每个数据文件后下载核对，清单最后上传。`complete` 仅写在源目录，标识完成方式。上传失败时保留本地批次，修复原因后重跑创建。校验值用于发现损坏，恢复时只使用可信来源。
- 默认仅清理本地超过 30 天且文件集合完整、标记完成的批次。可用 `--keep 7` 覆盖。旧版 SQL 文件、手工备份、下载目录和失败批次需要另行管理。

### 本机模拟异地恢复

```bash
root=deploy/backup/out/drill
bash deploy/backup/backup.sh create --out "$root/source" --mirror "$root/mirror"
# 从上一步输出取刚生成的批次名，更新 batch
batch=20261218T121731Z-4bd700f5
bash deploy/backup/backup.sh check --out "$root/source" --mirror "$root/mirror"
bash deploy/backup/backup.sh fetch --out "$root/fetched" --mirror "$root/mirror" --batch "$batch"
python3 -B deploy/backup/restore.py "$root/fetched/$batch"
```

`--mirror` 只使用指定的本地模拟目录，不连接 COS。已有同名下载时换一个空输出目录。首次演练前确认主机有足够的磁盘与内存。恢复程序只创建新环境，随机分配项目名、数据库卷、回环端口和目录，使用内部网络。顺序为校验、解包、启动空库、等候就绪、事务导入、比对记录、启动 Halo 与 Artalk、检查首页、归档、登录页和评论接口。结束后清理本次临时服务、卷和解包目录，在 `deploy/backup/out/sg-drill-*/result.json` 保留成功记录。若演练被强行中止，按日志里的唯一项目名核对遗留资源，不要在原站执行清卷命令。

实际灾难恢复须先在新主机准备相同版本与独立的配置、密码和密钥，验证下载批次。备份不含 `deploy/.env`、Caddy 证书或外部对象存储中的附件。先在空目录还原站点数据，单独启动数据库服务并等待健康，再对每个空库使用 `pg_restore --exit-on-error --single-transaction --no-owner --no-acl` 导入对应 dump，最后启动应用。参考 [restore.py](backup/restore.py) 的导入顺序。核对登录、文章、图片、插件、评论和统计后再切换访问地址。旧格式 `.sql.gz` 仍需解压后交给空库的 `psql`，不可混用。

### 正式接入与调度

1. 在私有 COS 桶配置专属前缀、服务端加密和 30 天生命周期。使用受限身份并确保支持上传、分片上传及回读。脚本不调用远端删除。参见 [腾讯云 COS Python SDK](https://cloud.tencent.com/document/product/436/12269)。
2. 用 Python 3.12+ 建立 `.venv`，在其中安装 `cos-python-sdk-v5`。仅在真实备份进程注入 `COS_BUCKET`、`COS_REGION`、`COS_PREFIX`、`COS_SECRET_ID`、`COS_SECRET_KEY`、可选的 `COS_TOKEN` 和 `BACKUP_WEBHOOK`。也支持 `deploy/.env` 中的单行字面值，进程环境优先。旧版 `COS_UPLOAD_CMD` 需要移除。
3. 正式运行设置 `BACKUP_REQUIRE_COS=1`。先手动执行 `create`，用 `fetch --batch "$batch" --out /独立下载目录` 从真实桶回读并演练。生产命令不带 `--mirror` 或 `--no-upload`。模拟或本地完成记录不能充当 COS 成功记录。
4. [sg-blog.cron](backup/sg-blog.cron) 是 Linux 模板。按实际路径调整后由运维账号安装为 `/etc/cron.d/sg-blog`，属主 root、权限 0644。每天 03:30 和 15:30 运行，每小时检查最近一次完整备份，超过 20 小时通知，以便在 24 小时目标前重试。确保机器时区正确，路径由可信管理员控制，具备 flock，并为日志配置轮转。整个主机或 cron 停摆时，需要另设外部心跳监测。
5. 失败时向 HTTPS Webhook 发送 `{"text":"…"}`，只含操作与异常类型。通知失败仍返回非零。每次启用或变更接收地址后应模拟一次失败并确认收到。执行 `python3 -B deploy/backup/test_backup.py -v` 可用回环接收器测试上传失败、漏跑、损坏、保留期、统计与带评论的 WAL 快照。建议每季度从远端再演练一次并记录总耗时。

## 发布和回退

见 [M5.8 发布与回退操作单](../docs/M5.8.md)。本机运行 [release_drill.py](verify/release_drill.py) 会创建临时站，在升级后新增文章、附件和评论，模拟正文故障并切回上一版，最后重新发布候选包。它只用于本地演练，不能指定线上站点。演练归档位于 Git 忽略的 `deploy/backup/out/sg-m58-*/`，以 `passed.json` 作为成功标记。

线上换主题前请保留当前完整主题包、配置和可回读的备份。主题回退只替换主题目录，保留数据库、上传文件和评论。涉及数据迁移时先停写，在隔离环境恢复并核对新增内容。

## 故障排查

**先看状态与日志**

```bash
docker compose -f deploy/docker-compose.yml --env-file deploy/.env ps
docker compose -f deploy/docker-compose.yml --env-file deploy/.env logs --tail 100 halo
```

| 症状 | 常见原因 | 处理 |
| --- | --- | --- |
| 浏览器访问域名返回 502 | Halo 尚未通过健康检查，Caddy 已就绪 | 看 `halo` 日志；首次启动需 30～60 秒 |
| Halo 容器反复重启 | 数据库连不上，或内存不足 | 确认 `halodb` 是 `healthy`；2C2G 上把 `JVM_OPTS` 调小 |
| `halodb` 反复重启，日志出现 `initdb: ... Operation not permitted` | 数据库数据目录被绑定挂载到 Windows 路径（DrvFs 不支持 `chmod`） | 确认 `docker-compose.yml` 里是 `halodb_data:/var/lib/postgresql/data`，不要改成 `./data/db`；见「数据目录」 |
| 改了 `POSTGRES_PASSWORD` 后连不上数据库 | 该变量只在数据目录**首次初始化**时生效 | 用旧密码改回去；确需改密码就进容器执行 `ALTER ROLE halo PASSWORD '...'`，别删数据目录 |
| 证书申请失败 | DNS 未解析、80/443 未放行，或触发了速率限制 | `docker compose logs caddy`；修好后等待限额窗口重置 |
| `curl localhost:8090` 通、域名不通 | Caddy 没起来 | 确认启动命令带了 `-f deploy/docker-compose.prod.yml` |
| 端口被占用 | 本机已有 8090/80/443 服务 | `ss -ltnp` 找出占用者；Halo 端口只在 `.env` 之外的 compose 文件中定义 |
| `docker compose` 报变量为空 | 漏了 `--env-file deploy/.env` | 补上参数，或用 `bash deploy/verify/static-check.sh --vars` 复查 |
| 脚本报 `\r: command not found` | Windows 检出时被转成 CRLF | 已由 `.gitattributes` 的 `eol=lf` 防住；用 `static-check.sh --eol` 复查 |

**提交或上线前的自检**

```bash
bash deploy/verify/static-check.sh --all      # 静态：语法、变量、EOL、手册
bash deploy/verify/boot-test.sh               # 启动级：真实起站 + 数据落盘验证
```

