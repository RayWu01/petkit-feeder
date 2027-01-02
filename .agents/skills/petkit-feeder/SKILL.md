---
name: petkit-feeder
description: 用 P*KIT 云端管理 D4 喂食机的定时出粮和立即出粮：查看计划、设置或修改出粮时间与份数、删除餐次、现在出粮（如“现在就出1份粮”），并处理登录过期（自动刷新，失败时提示用户重新登录）。同时提供适合新手的本地网页面板，以及命令行和 AI skill。当用户提到 P*KIT 喂食机、D4、定时出粮、现在喂/立即出粮、修改喂食时间、出粮份数或登录过期时使用。
---

# P*KIT D4 喂食机

本 skill 通过 `api.petkit.cn` 管理 P*KIT D4 喂食机。只支持 D4；如果账号下没有 D4，如实告知，不要套用其他机型的协议。接口与字段依据见 `references/protocol.md`。

## 先记住这些事实

- **定时计划**用 `d4/feed` 读取、`d4/saveFeed` 保存。抓包里的 `d4/saveDailyFeed` 是**立即出粮**，不是定时计划；不要拿它设置定时。
- 云端定时 `time` 是当天秒数（`08:00` = `28800`），按设备本地墙上时间解释；对这台抓包设备就是 `Asia/Shanghai`。命令行统一写 `HH:MM`。
- 云端 `amount` 是克数。设备详情里的 `settings.factor` 是每份克数（抓包设备为 10g/份）。命令行用 `--portions` 收份数，自动用 `factor` 换算；D4 单次限 1–5 份。
- 云端星期编号：**1=周日，2=周一，…，7=周六**。命令行 `--days` 支持 `daily`、`workdays`（周一到周五）、`weekends`，也支持 `mon`/`周一`、`2` 等；省略 `--days` 的含义见各命令说明。
- 登录状态默认保存在 `~/.petkit-feeder/state.json`，权限 0600；如果主目录不可写（例如运行在沙箱中的本地面板），会自动改用仓库根目录的 `.petkit-feeder/state.json`（已 gitignore，权限同样为 0600）。也可用 `PETKIT_FEEDER_STATE_DIR` 显式指定目录。状态里保存会话、账号标识和会话绑定的客户端指纹，**不保存密码**。不要读取抓包文件里的旧令牌当登录凭据，也不要自己伪造状态文件。

命令里的 `python3` 带 `-B`，避免在 skill 目录写字节码缓存。脚本路径相对本 skill 根目录：

```bash
PY="python3 -B scripts/petkit_feeder.py"
$PY --help
```

## 给小白的本地网页面板

如果用户想自己直观地看计划、改时间或点按钮出粮，尤其是用户明确说“不会用命令行 / 不想开终端”时，优先推荐仓库根目录的本地网页面板（不是本 skill 子目录）：

```bash
python3 -B app.py
```

更简单的方式是让用户双击仓库根目录的启动文件：macOS 用 `start.command`，Windows 用 `start.bat`，Linux 用 `start.sh`。浏览器会自动打开面板，之后全程用鼠标操作；详细步骤见仓库根目录的 `README.md`。网页面板与本 skill 共用同一套登录状态目录选择规则和核心逻辑：用户在网页登录后，不必再让用户到终端重复登录；不要在网页正在使用时擅自改动同一账号的计划。若用户反馈“无法保存登录状态 / Operation not permitted”，说明运行环境不允许写入主目录；新版会自动退回仓库内 `.petkit-feeder`，重启面板再登录即可。

## 常见自然语言意图

- **“现在就出 1 份粮 / 现在喂它 1 份 / 立刻出粮 2 份”**：用户是在明确要求立即出粮，执行 `$PY feed-now --portions 1 --yes`（份数按用户说的替换）。不要再重复问“是否现在出粮”，用户已经确认；也不要顺带修改定时计划。完成后汇报“已提交立即出粮，份数/克数”，并说明没有修改定时计划。
- **“每天 8 点喂 1 份、18 点喂 2 份”**：属于定时计划，用 `plan set --days daily --meal 08:00=1 --meal 18:00=2`，此时绝不能执行 `feed-now`。
- **“把 8 点那餐改到 8 点半”**：先 `plan show`，再用 `plan change --from 08:00 --to 08:30`；只改份数用 `plan change --from 08:00 --portions 2`。
- **“把每天的 8 点餐删掉”**：先 `plan show` 确认现有餐次，再 `plan remove --time 08:00`。

## 标准流程

1. **先读现状**：执行 `plan show`。只有账号下有多台 D4 时才需要先执行 `devices`，再在命令里加 `--device-id ID`。
2. **按用户意图修改**；改完检查输出里的 `ok`、`changedDays`、`message` 和 `days`。
3. 保存成功后脚本会自动重新读取并核对。若返回“已提交保存，但重新读取与预期不一致”，先 `plan show` 查看实际结果，不要盲目重复保存。
4. 用自然语言向用户汇报：哪些天、哪些时间、几份（以及克数），并说明其他餐次是否保留。

### 登录过期或未登录

任何命令可能返回退出码 `3`，JSON 中带 `"error": "auth_required"`、`"authRequired": true`、`loginCommand`：

1. 告诉用户登录已过期或尚未登录，需要重新输入 P*KIT 账号和密码。
2. **请用户在自己的终端里运行**（使用脚本的绝对路径，而不是让用户把密码发到对话里）：

   ```bash
   python3 -B /absolute/path/to/petkit-feeder/scripts/petkit_feeder.py login
   ```

   终端会依次提示输入 P*KIT 账号（手机号或邮箱）和密码；密码输入时不回显。
3. 用户确认登录成功后，重试刚才的操作。不要索取、转述或记录密码，也不要建议把密码写进命令参数、脚本或文件。
4. 若登录命令退出码为 `4`（`auth_failed`），请用户重新运行 `login` 核对账号和密码。`--password-stdin` 只用于受控自动化测试，不要用它绕过交互登录。

脚本会先尝试用本地会话自动刷新；只有刷新失败或没有可用会话时才要求重新登录。刷新成功属于正常流程，不必打断用户。

## 修改定时计划

以下命令都在读取当前完整 7 天计划后做局部修改，保存后重新读取核对。需要多设备时给每条命令加 `--device-id ID`。

### 替换所选日期的全部餐次

```bash
$PY plan set --days daily --meal 08:00=1 --meal 18:00=2
$PY plan set --days workdays --meal 07:30=1 --meal 19:00=1
```

- `--meal HH:MM=份数` 可重复，按时间排序；同一天不能重复时间。
- **`plan set` 会用给出的餐次替换所选日期的全部餐次**，其他日期不变。
- 省略 `--days` 等于 `daily`，即替换七天的全部餐次；只在用户明确要设置每天时省略。
- 示例：用户说“每天 8 点喂 1 份、18 点喂 2 份”，执行第一条。若只想改周一至周五，先 `plan show`，再用 `--days workdays` 并列出工作日要保留的全部餐次。

### 只改已有餐次的时间或份数（优先用这个）

```bash
$PY plan change --from 08:00 --to 08:30
$PY plan change --from 08:00 --to 08:30 --portions 2
$PY plan change --from 18:00 --portions 1 --days mon,wed,fri
```

- `--from` 是现有餐次时间；`--to` 省略时只改份数，`--portions` 省略时只改时间；至少给一项。
- 其他餐次（包括同一天的其他时间）原样保留。
- 省略 `--days` 时，修改**所有包含 `--from` 餐次的日期**；例如每天都有 08:00 就一次改七天。只想改部分日期时显式传 `--days`，此时所列每一天都必须存在该餐次，否则整体不写入。
- 新时间与同一天已有餐次冲突、或指定日期没有该餐次时，命令以退出码 `2` 结束且不保存。
- 用户说“8 点”但无法确定是 08:00 还是 20:00 时，先看当前计划；仍有歧义就问用户，不要猜。

### 删除或清空

```bash
$PY plan remove --time 08:00
$PY plan remove --time 18:00 --days weekends
$PY plan clear --days weekends --yes
```

- `plan remove` 只删一个餐次，其他餐次保留；省略 `--days` 时作用于所有包含该餐次的日期。
- `plan clear` 清空所选日期的全部餐次，需要 `--yes`；省略 `--days` 会清空七天。只在用户明确要求清空时使用，并先确认范围。

### 暂停状态

输出中的 `pausedDays` 和 `message` 会标出被暂停的日期（`suspended=1`）。修改、新增或清空餐次都**不会自动恢复**暂停状态；若用户要求的是“设置后会正常出粮”，要明确提醒用户在 P*KIT App 中恢复被暂停的计划，不能把“保存成功”说成“已恢复出粮”。

## 立即出粮

只有用户明确要求“现在喂/立即出粮”时才执行，绝不能因为用户要设定时计划而顺带立即出粮。用户不必说出 `--yes`，这是给脚本的内部安全开关；用户已经明确说“现在出 1 份”时由 agent 加上：

```bash
$PY feed-now --portions 1 --yes
```

- 必须带 `--yes`；不修改定时计划。
- 这是物理动作，脚本不会自动重试。如果返回 `network_error`，告诉用户请求结果未知，先看机器/P*KIT App 的实际出粮情况，不要马上重复发送。
- 如果用户没有明确说立即出粮，不要运行该命令。

## 输出与退出码

所有命令向 stdout 输出一个 JSON：

- 成功：`ok: true`，通常有 `action`、`message`、`device`；计划命令还有 `days`、`changedDays`。
- 失败：`ok: false`，有 `error`、`message`；登录过期另有 `authRequired`、`loginCommand`。
- 不要把 JSON 中的会话信息或原始请求头转述给用户；汇报用 `message` 和 `days` 即可。

| 退出码 | 含义 | 处理 |
|---|---|---|
| `0` | 成功 | 按 `message` 向用户汇报 |
| `1` | API 或网络错误 | 说明错误；网络失败时不要自动重试写操作 |
| `2` | 参数错误/需要确认/多设备需指定 | 修正参数；多设备时让用户选择 `--device-id` |
| `3` | 未登录或会话过期 | 按上面的登录流程请用户在终端 `login` |
| `4` | 账号密码登录失败 | 请用户重新运行交互式 `login` |
| `5` | 保存后核对不一致 | 先 `plan show` 查实际计划，不盲目重存 |

## 维护

- 协议依据、字段和抓包/公开源码来源见 `references/protocol.md`。
- 改脚本后运行离线测试（不访问真实设备）：

  ```bash
  cd /absolute/path/to/petkit-feeder
  python3 -B -m unittest discover -s tests -p 'test_*.py' -v
  ```
