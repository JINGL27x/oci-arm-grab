# 甲骨文免费 ARM 抢机 · GitHub Actions 版

电脑关机也能抢。GitHub 每 10 分钟触发一次,一次运行内部**每 2 分钟打一轮、连打 5 轮**(≈10 分钟),
每轮对 3 个可用性域 × 2 种规格各试一次。抢到就开一个标题为「抢到了」的 Issue 写明公网 IP,
并把本工作流自动停用。

> 为什么不直接把 cron 写成 `*/2`?GitHub 定时任务最小粒度是 5 分钟,写 2 分钟不会生效。
> 所以真正让频率降到 2 分钟的是"运行内部循环",不是 cron。

只创建始终免费额度内的东西:A1.Flex 优先 2 核 12G、降级 1 核 6G,引导卷 200 GB,自动分配公网 IPv4。

## 一次性配置

### 1. 填 3 个 Secrets

仓库 → **Settings → Secrets and variables → Actions → New repository secret**

| 名称 | 填什么 |
| --- | --- |
| `OCI_CONFIG` | 本机 `~/.oci/config` 的全部文本。`key_file=` 那行不用改,工作流会删掉并换成 runner 上的路径 |
| `OCI_KEY` | API 私钥全文,包含 `-----BEGIN PRIVATE KEY-----` 和 `-----END PRIVATE KEY-----` 两行 |
| `SSH_PUB` | `~/.oci/vm_key.pub` 的全部内容,单行 `ssh-rsa AAAA...` |

粘贴进 Windows 的换行符(`\r`)工作流会自动清掉,不用手动处理。

### 2. 手动跑一次验证

Actions → 左侧「甲骨文免费 ARM 抢机」→ **Run workflow**。

正常的话日志里会看到 `区域 us-ashburn-1`、`使用现有公共子网:...`,
然后是 `===== 第 1/5 轮 =====`、每轮 6 行 `没容量(...)`,约 10 分钟后
`本次运行结束(exit 0)`。**这就是成功连上了,只是没容量。**

想验证「抢到之后」那段(开 Issue + 自动停用)不用真等一台机器:
Run workflow 时勾上 **test_notify**,它会伪造一份成功结果,只跑 Issue 和停用逻辑,
不会创建任何实例。验证完记得删掉那个测试 Issue、并在 Actions 页面重新 Enable。

如果看到 `[配置错误]` 并以 `2` 退出,多半是 Secrets 填错或密钥失效。

### 3. 就绪

定时已经默认开着,不用再操作。

### 4. 配接力令牌(强烈建议)

**GitHub 的定时器 2026-11 期间掉单严重**——有人实测 10 分钟粒度的 cron 掉单率约 97%,
配了每天 144 次,77 小时里只跑了 15 次;而且掉单是静默的,不报错、不留记录。
所以光靠 cron,可能一天只跑几次。

对策是让工作流**自己预约下一次**:每次运行一开始就把下一次排进队列,上家跑完下家立刻接上,
形成一条不依赖 GitHub 定时的接力链。需要加一个 `PAT_DISPATCH`:

1. 打开 https://github.com/settings/personal-access-tokens/new
2. Token name 填 `oci-arm-grab-dispatch`
3. Expiration 选 **90 天**(到期前要重新生成,否则接力会断)
4. Repository access → **Only select repositories** → 只勾 `oci-arm-grab`
5. Permissions → Repository permissions → **Actions: Read and write**(只需要这一项)
6. Generate token,复制 `github_pat_...` 那串
7. 仓库 → Settings → Secrets and variables → Actions → New repository secret
   名字填 `PAT_DISPATCH`,值粘贴进去

没有这个 secret 也能跑,只是退化成"只靠 GitHub 定时",覆盖会很稀。
接力断了也不怕:GitHub 定时偶尔总会触发一次,那一跑就把链条重新接上。

## 抢到之后

- 仓库里会出现 Issue **「抢到了」**,里面是公网 IP 和一条现成的 ssh 命令。
- 工作流自动停用,不会重复抢(下一轮即使跑起来,脚本也会先发现已有实例然后退出)。
- 建议把仓库转为私有:`gh repo edit --visibility private`。转私有后每月只有 2000 分钟
  Actions 额度,但工作流已经停了,不再消耗。

## 几个必须知道的事

**仓库要设成 Public。** 每 10 分钟一次 = 每天约 144 次运行,私有仓库的 2000 分钟/月
撑不过 3 天。公共仓库的标准 runner 不计费。代价是日志和 Issue 公开可见。

**定时不是准时的。** GitHub cron 最小粒度 5 分钟,实际普遍延迟 3~15 分钟,高峰期偶尔跳过。
等效于平均 10~20 分钟抢一次。

**60 天没人动,定时会被自动停用。** 这是 GitHub 对公共仓库的规则(仓库没提交活动就停
schedule)。如果 60 天都没抢到,需要手动到 Actions 页面点一次 Enable。

**只在家里区域抢。** 免费 A1 只在主区域(这里是 `us-ashburn-1`)有额度,换区域不一定行。

## 本地调试

```bash
pip install -r requirements.txt
python grab_once.py     # 直接读本机 ~/.oci/config
```

退出码:0 = 正常(没容量 / 已有实例 / 抢到了),2 = 配置或鉴权有问题。

## 安全

- 私钥只存在 GitHub Secrets 和 runner 的临时目录里,不落仓库。`.gitignore` 已挡掉 `*.pem`、`.oci/`、`config`。
- 想立刻废掉这套密钥:甲骨文控制台 → 我的概要信息 → API 密钥 → 删除对应指纹,立即生效。

## 出错了怎么办

先别慌,**绝大多数"看着像报错"的行其实都是正常的**。按这张表对:

| 日志里看到 | 意思 | 要不要管 |
| --- | --- | --- |
| `没容量(InternalError)` | 甲骨文当前没有空余的 A1 容量 | 不用管,这是常态 |
| `没容量(Out of host capacity)` | 同上 | 不用管 |
| `没容量(TooManyRequests)` | 打太快被限流了一次 | 不用管,下一轮继续 |
| `网络异常(ConnectTimeout / ReadTimeout)` | 这一发没打中,其它照常 | 不用管 |
| `额度已满(LimitExceeded / QuotaExceeded)` | 可能已有实例,或免费额度用尽 | 去控制台确认一次 |
| `[配置错误]` 且退出码 2 | Secrets 填错、密钥失效、权限不足 | **要管** |
| 整次运行 `timeout` 被杀 | 超过 20 分钟上限 | 偶发不用管 |

### 真红了,三步

1. **看最后 30 行日志**,那句 `[配置错误]` 后面通常直接写明原因:

   ```bash
   gh run view <run-id> --log | tail -30
   ```

2. **修**。Secrets 的问题就在 Settings → Secrets 里重填一遍,不用改代码。

3. **修好之前先止血**,免得每 10 分钟红一次把邮箱刷爆:

   ```bash
   gh workflow disable grab.yml --repo JINGL27x/oci-arm-grab
   # 修好之后
   gh workflow enable grab.yml --repo JINGL27x/oci-arm-grab
   ```

   网页上就是 Actions → 左侧工作流 → 右上角 `...` → Disable / Enable。

### 最常见的一种:密钥失效

如果你的电脑重装、私钥文件丢了,或者去甲骨文控制台把那条 API 密钥指纹删了,
之后每次运行都会在第一步就返回 401。修法二选一:

- 把新的私钥全文重填进 `OCI_KEY`(其它两项不用动);
- 或者在控制台重新生成一对 API 密钥,这时 `OCI_CONFIG` 里的 `fingerprint` 也一起换掉。

## 运行节奏小抄

- 一次运行内部:**每 2 分钟一轮,连打 5 轮,约 10 分 40 秒**。
- 每轮 6 发(3 个可用性域 × 2 种规格),**发与发之间隔 20 秒** —— 实际是每 20 秒打一次。
- GitHub 每 10 分钟触发一次,但会延迟 3~15 分钟,所以两段运行之间**可能出现几分钟空窗**。
  这是 GitHub 调度特性,脚本消不掉。
- 每天触发 144 次 × 每次覆盖 10.7 分钟 ≈ 1540 分钟 > 1440 分钟,理论上是全天覆盖,
  实际因延迟会有零星空窗。
