# 甲骨文免费 ARM 抢机 · GitHub Actions 版

电脑关机也能抢。GitHub 每 10 分钟跑一次,每次对 3 个可用性域 × 2 种规格各试一次,
抢到就开一个标题为「抢到了」的 Issue 写明公网 IP,并把本工作流自动停用。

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
然后是 6 行 `没容量(Out of host capacity)`,最后 `6 次都没容量,本次结束(exit 0)`。
**这就是成功连上了,只是没容量。**

如果看到 `[配置错误]` 并以 `2` 退出,多半是 Secrets 填错或密钥失效。

### 3. 就绪

定时已经默认开着,不用再操作。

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
