# P*KIT D4 协议与实现依据

核对日期：2027-01-01（Asia/Shanghai）。目标是工作区抓包对应的中国区 D4 喂食机（`https://api.petkit.cn/6/`）。

## 1. 抓包实际包含什么

工作区 `api.petkit.cn/6/...` 下的 56 个文件都是**响应 JSON**，每个文件只有 `{"result": ...}` 或类似顶层键，没有 Charles 会话文件，也没有请求方法、URL 参数、请求头或请求体。因此不能直接从抓包还原请求格式；请求契约由公开的社区客户端实现补全，并用离线模拟服务器验证。

抓包中与喂食直接相关的响应：

| 接口 | 抓包里的 `result` |
|---|---|
| `user/login` | 包含 `session.id`、`userId`、`expiresIn=129600`、`createdAt`、`platform=ios`、`xclient=ios(27.2.1;iPhone14,2)`；这些值属于私密数据，不复制到 skill |
| `d4/device_detail` | D4 名称、`settings.factor=10`、`timezone=8.0`、`locale=Asia/Shanghai`、`multiFeed=true`；还包含 MAC/SN/secret 等，不应输出这些字段 |
| `d4/saveDailyFeed` | `id=r62770-1`、`time=62770`、`amount=10`、`src=3`、`status=0`、`isExecuted=1` |
| `d4/dailyFeeds` / `dailyFeeds1..3` | 当天的立即喂食记录，`time=41814`、`62770` 分别在 `src=4`、`src=3`，`amount=10`；后续记录显示实际完成时间 |
| `d4/feedStatistic` / `feedStatistic1..2` | 当天各时间点的实际出粮克数 |

关键判断：

- `time` 是当天秒数：`41814` = 11:36:54，`62770` = 17:26:10，与抓包响应里的完成时间（+8 时区）吻合。
- `amount` 是克数：`10` 对应设备的 `factor=10`，即 1 份。
- `d4/saveDailyFeed` 的响应在约 3 秒后即完成（`17:26:10` 提交、`17:26:13` 完成），且抓包中没有任何周期计划。它是**立即出粮**接口，不是定时计划。定时计划应读 `d4/feed`、写 `d4/saveFeed`。

## 2. 已核验的只读真实请求

2027-01-01 使用抓包里尚未到期的 iOS 会话，只执行了只读请求（`group/family/list`、`d4/device_detail`、`d4/feed`）和一次 `user/refreshsession`，没有调用 `saveFeed`、`suspendFeed`、`saveDailyFeed` 等写入/出粮接口：

1. 用 Android `X-Client` 发送 `group/family/list`，服务器返回 HTTP 200 和 `{"error":{"code":5,"msg":"Session timed out. Please log in again."}}`。
2. 改用该会话响应的 `session.xclient`：`ios(27.2.1;iPhone14,2)`，同一个令牌返回真实的设备列表。
3. `d4/device_detail` 返回 `factor=10`、`locale=Asia/Shanghai`。
4. `d4/feed` 返回 `result.feedDailyList` 的 7 天数据，抓取时七天 `items` 均为空。
5. 将本地过期时间设到过去后，`user/refreshsession` 请求成功，之后 `group/family/list` 仍能正常返回。

由此确认：**P*KIT 会话与创建它的 `X-Client` 指纹绑定**。skill 必须保存登录响应里的 `session.xclient`，并在该会话的普通请求和刷新请求中原样复用；不能固定发送 Android 指纹。抓包里设备当前的定时计划的确是空的。

**未在真实设备上验证的写入**：`d4/saveFeed` 的请求体和 `d4/saveDailyFeed` 的请求体未向真实服务器发送。前者来自下列公开客户端和其单元测试，后者与抓包响应结构吻合；两者都由本地模拟服务测试。第一次真正修改前，建议先调用 `plan show` 确认读取正常；写入后脚本会自动重新读取核对。

## 3. 请求格式

### 共同请求头

以下值来自社区客户端 `pypetkitapi` 的当前实现，登录使用 Android 指纹：

```text
Accept: */*
Accept-Language: en-US;q=1, it-US;q=0.9
Accept-Encoding: gzip, deflate
Content-Type: application/x-www-form-urlencoded
User-Agent: okhttp/3.14.9
X-Img-Version: 1
X-Locale: en-US
X-Client: android(16.1;23127PN0CG)
X-Hour: 24
X-TimezoneId: Asia/Shanghai
X-Timezone: 8.0
X-Api-Version: 13.2.1
```

- `X-Timezone` 是当前时区相对 UTC 的小时偏移字符串，例如 `8.0`。
- 受保护接口额外发送两个相同的会话头：

  ```text
  F-Session: <session.id>
  X-Session: <session.id>
  ```

- 会话已存在时，`X-Client` 使用该会话保存的 `xclient`，而不是固定 Android 值。
- 所有 POST 使用 `application/x-www-form-urlencoded`。请求以 JSON 解析，成功响应一定有 `result`，失败响应为 `{"error":{"code":..., "msg":"..."}}`。
- 常见错误码：`5` 会话过期或指纹不匹配；`122` 账号密码错误；`125` 邮箱未注册；`1` 服务繁忙；`703` 设备不存在。

### 登录

`POST user/login`（完整 URL：`https://api.petkit.cn/6/user/login`），无会话头，`X-Client` 使用 Android 指纹。表单：

```text
oldVersion=13.2.1
client=<Android 客户端信息字典的 Python str 表示>
encrypt=1
region=cn
username=<P*KIT 账号>
password=<密码的 32 位小写 MD5>
```

`client` 字典包含 `locale=en-US`、`name=23127PN0CG`、`osVersion=16.1`、`phoneBrand=Xiaomi`、`platform=android`、`source=app.petkit-android`、`version=13.2.1`、`timezoneId`、`timezone`。密码 MD5 只是应用协议，不是本地保存方式；skill 不保存明文或 MD5。

成功响应的 `result.session`：

```json
{
  "id": "...",
  "userId": "...",
  "expiresIn": 129600,
  "platform": "android",
  "createdAt": "2027-01-01T09:14:23.600+0000",
  "xclient": "android(16.1;23127PN0CG)"
}
```

`expiresAt` 由 `createdAt + expiresIn` 算出（抓包会话为 36 小时）。

### 刷新会话

`POST user/refreshsession`，携带旧会话头和 **与旧会话匹配的 `X-Client`**，表单仅：

```text
oldVersion=13.2.1
```

响应同样从 `result.session` 取新会话。客户端先检查本地 `expiresAt`；已过期则先刷新。任何受保护请求返回错误码 `5` 时也会尝试刷新一次并重放原请求。刷新在认证层面失败（错误码 5/122/125 或 HTTP 401/403）时清空本地会话，退出码 3，提示用户运行交互式 `login`；网络错误不会误报为密码过期。

### 设备列表与详情

| 操作 | 请求 | 参数 |
|---|---|---|
| 家庭/设备列表 | `GET group/family/list` | 无 |
| D4 详情 | `POST d4/device_detail` | 表单 `id=<deviceId>` |

从 `group/family/list` 的每个 `result[].deviceList[]` 中筛 `deviceType == "D4"`；设备 ID 为 `deviceId`，显示名为 `deviceName`，计划条目里的 `deviceType` 使用列表项的数字字段 `type`（D4 通常为 `11`，不是详情里的 `typeCode`）。

只从 `d4/device_detail` 取展示/换算所需的 `name`、`settings.factor`、`locale`；不输出 `mac`、`sn`、`secret` 等。

### 读取定时计划

`POST d4/feed?deviceId=<deviceId>`，无请求体。`result` 形如：

```json
{
  "feedDailyList": [
    {
      "count": 2,
      "items": [
        {
          "amount": 10,
          "amount1": 0,
          "amount2": 0,
          "deviceId": 123456,
          "deviceType": 11,
          "id": 28800,
          "name": "",
          "petAmount": [],
          "time": 28800
        }
      ],
      "repeats": "1",
      "suspended": 0,
      "totalAmount": 10,
      "totalAmount1": 0,
      "totalAmount2": 0
    }
  ]
}
```

- `feedDailyList` 一般有 7 项，`repeats` 的 `"1"`…`"7"` 分别代表周日…周六。
- `time` 是当天秒数；`amount` 是单次出粮克数。
- `suspended=1` 表示该天计划被暂停；修改其他餐次时保留这个标记。
- 实现也接受响应顶层直接是 `feedDailyList` 列表，或 `result` 自身就是列表，以兼容字段包装变化；空/缺失列表视为七天都没有餐次。

### 保存定时计划

`POST d4/saveFeed`，表单：

```text
deviceId=<deviceId>
feedDailyList=<7 天 JSON 数组的紧凑字符串>
```

数组每一项按 `repeats=1..7` 升序、包含 7 天；每个 `items[]` 规范化为以下字段：

```json
{
  "amount": 20,
  "amount1": 0,
  "amount2": 0,
  "deviceId": 123456,
  "deviceType": 11,
  "id": 64800,
  "name": "",
  "petAmount": [],
  "time": 64800
}
```

新建/改时间时 `id=time`；未改动的既有条目保留其原 `id`、`name`、`petAmount` 和 `amount1/2`。`count`、`totalAmount` 等汇总由客户端重新计算。保存后重新调用 `d4/feed`，按所选日期比较 `(time, amount, amount1, amount2)` 的有序列表；不一致则退出码 5。

份数换算：`grams = portions × settings.factor`。D4 单次 1–5 份（该范围参考社区客户端 D4 单次出粮有效值 10/20/30/40/50g 与 10g/份）。

### 立即出粮

`POST d4/saveDailyFeed`，表单：

```text
day=<设备时区当天 YYYYMMDD>
deviceId=<deviceId>
name=
time=-1
amount=<份数 × factor>
```

抓包中设备返回的结果是：

```json
{
  "id": "r62770-1",
  "time": 62770,
  "amount": 10,
  "src": 3,
  "status": 0,
  "isExecuted": 1
}
```

这与社区客户端 `build_manual_feed_params` 的 `day/deviceId/name="" /time="-1"/amount` 完全吻合。该调用不修改周期计划；CLI 要求显式 `--yes`，且不会自动重试物理出粮命令。

## 4. 本地状态与过期处理

状态文件：

```text
~/.petkit-feeder/state.json        （默认；目录 0700，文件 0600）
<仓库>/.petkit-feeder/state.json   （主目录不可写时的回退；已 gitignore）
```

可用 `PETKIT_FEEDER_STATE_DIR` 改目录（测试用）；`PETKIT_FEEDER_BASE_URL` 改基址（仅测试/代理，正常都用官方地址）；`PETKIT_TIMEZONE` 覆盖时区（默认 `Asia/Shanghai`）。

目录选择规则：显式 `PETKIT_FEEDER_STATE_DIR` 优先且不自动回退；否则先选已有 `state.json` 且可写的候选目录（主目录优先），再选可写候选，顺序为 `~/.petkit-feeder` → `<仓库>/.petkit-feeder`。通过创建目录并写入/删除 0700/0600 权限的探测文件来确认可写。这样在 macOS 沙箱（如某些 AI Agent 工作区）里主目录不可写时，网页面板和命令行仍会自动共用同一份仓库内状态。真实环境曾出现主目录不可写报 `Operation not permitted`，改用仓库内状态后登录才能成功保存。

状态只保存：

```json
{
  "version": 1,
  "username": "<账号，供显示/记录>",
  "region": "cn",
  "timezone": "Asia/Shanghai",
  "session": {
    "token": "<session.id>",
    "userId": "...",
    "createdAt": "...",
    "expiresIn": 129600,
    "expiresAt": "...",
    "xclient": "android(16.1;23127PN0CG)"
  },
  "lastDeviceId": 123456
}
```

不保存密码或其 MD5。状态写入使用同目录临时文件 + `os.replace` 原子替换。认证失败并清空会话时保留账号、时区和上次设备。

## 5. 公开源码来源

以下为独立社区项目，不是 P*KIT 官方文档；协议可能变化。核对时 `main` 的最新提交为 `c14adf83cbf54e74062cf5d3ff9a4c5e6bcf6dfb`（2026-12-22，版本 1.31.3，MIT）：

- 客户端、登录、会话刷新、请求头：<https://github.com/Jezza34000/py-petkit-api/blob/main/pypetkitapi/client.py>
- 接口与常量：<https://github.com/Jezza34000/py-petkit-api/blob/main/pypetkitapi/const.py>
- `saveFeed`/`saveDailyFeed` 请求体、D4 份数范围：<https://github.com/Jezza34000/py-petkit-api/blob/main/pypetkitapi/command.py>
- 定时计划模型：<https://github.com/Jezza34000/py-petkit-api/blob/main/pypetkitapi/feeder_container.py>
- 命令与计划参数测试：<https://github.com/Jezza34000/py-petkit-api/blob/main/tests/test_command.py>

抓包本身只用于响应结构、字段含义和设备参数，不包含或复制任何凭据到 skill 文件。

## 6. 维护提示

- 如果 `d4/feed` 或 `d4/saveFeed` 的响应包装变化，先改 `plan_to_model()` 并补测试，不要绕过读取核对。
- 如果登录后服务器提示会话无效，优先检查 `session.xclient` 是否被保存并随请求发送。
- 不要对真实设备做“测试性”立即出粮；离线测试覆盖了表单/头/错误分支，写操作在真实环境仍需谨慎。
- 修改后运行：

  ```bash
  cd <petkit-feeder skill 目录>
  python3 -B -m unittest discover -s tests -p 'test_*.py' -v
  ```
