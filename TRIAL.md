# 单席分级试音接口

控台继续使用 README 中的 JSON HTTP 约定和冻结拍出处。`mode`、`cue` 与普通返听同义。新增标识使用正整数。`request_id` 由调用方提供，同一办理入口按原号识别重投。`start_receipt_id` 指向本场、本冻结拍、本席的正式听单。`max_step` 为正整数，以样值为单位。

| 对端与操作 | 请求字段 | 首次成功响应字段 |
| --- | --- | --- |
| 控台 `POST /monitor_trial` | `request_id`, `take_id`, `frame_id`, `seat`, `start_receipt_id`, `mode`, `cue`, `max_step` | HTTP 201，`trial_id`, `plan_id`, `target_sample` |
| 控台 `POST /monitor_takeover` | `request_id`, `trial_id`, `mode`, `cue` | HTTP 200，`trial_id`, `plan_id`, `target_sample` |
| 席端 `POST /trial_step` | `request_id`, `trial_id`, `plan_id` | HTTP 200，`step` |
| 控台 `GET /monitor_trial/{trial_id}` | 路径中的试音号 | HTTP 200，`trial` |

新入口的成功响应沿用 `status: "ok"`。开办或改目标尚待核实可返回 202，带 `trial_id`。查单返回控台已核实的实领情况，连线恢复后可核回。待核的查单返回 202，仍带当前已知的 `trial`。未知试音号返回 404。已办成的开办、改目标和步进用原号重投时复领当次结果。同号改参返回 409。

`step` 含 `trial_id`、`plan_id`、`sequence`、`sample` 和 `frame`。`sequence` 从 1 开始，按本次试音的实际逐级交付排序，改目标也沿用该顺序。起始听单由 `start_receipt_id` 单独引用。`trial` 含 `trial_id`、`seat`、`start_receipt_id`、`frame`、`state` 和按实领序排列的 `steps`。状态使用 `pending`、`running` 或 `complete`。起始值或接管时实领值已经等于新目标时，该方案到达目标。已经到达的方案没有新的步进可首办。

全服务选用并公布一种旧步截止口径。封停口径下，席端确认封停后旧步停止，等待新方案装妥时保持当时的级值。装妥口径下，旧步可在新目标装妥前先交付，若已因此到达旧目标，改目标首次办理返回 409。两种口径下，截止后仍能按原请求复领已交付的旧级。请说明控台如何连接席端，以及两端如何各自启动并用原库重开。已装妥且仍有交付资格的方案可在控台停机时继续办理。

普通首领指 `/monitor_get` 的新签发，试音从开办到控台核齐终态及完整实领前保护该场该席。`/receipt_get/{receipt_id}` 继续复领原听单。`/finish_take` 在核不齐时返回 409，成功时在原响应外增加本场的 `trial`，返回冻结的终态和完整实领序列。没有试音的结场件用原格式，已有结场件照原样复领。

## 排练演练

用 `foldback` 外层提示接线封拍 20，干声 A=100、B=80。B 席采用 `normal`，起始提示 −87 对应 40，开办提示 −40 对应旧目标 87，改目标提示 −80 对应 47。最大级差取 20。先取得旧方案 60，随后让 80 实际办成而响应丢失。改目标装妥后停控台，席端继续交付 60、47。再投原 80 领回同一份原执，首次迟到的旧方案请求返回 409。控台在证据尚欠时不能签结场，核齐后可查到 60、80、60、47 及各级所属方案。

把改目标改在只交付了 60 时，新方案首步就是 47。若旧方案已交到 87 才首次申请改目标，应返回 409 并保有原终态。也可把旧 87 的首次请求递到公布的截止点前后，观察它是否还有交付资格。

`python3 -B trial_lab.py` 用现有普通听单验证演练输入和环回失答夹具。`prepare_rehearsal(client)` 提供冻结拍与起始原听单。`relay(port)` 给出一个代理客户端和丢回复器。`discard_next(method, path)` 让下一次匹配请求抵达上游，只在收到完整响应后断开下游。调用者可在夹具返回的队列里核对被丢弃的实际响应。

运行清单沿用 API 格式。`verify` 核对业务，断言失败时返回非零。`demo` 发实际 HTTP 请求并展示实领和结场结果。基线的两条入口运行 V1 回归及双席演练，实现试音后也应由运行清单核对并展示这条新链路。
