# AIR / SERVICE运行手册

更换班次或复算派单时使用。先确认 `/health` 返回 `ok`，再检查以下入口和凭证中的 `run_id`。

| 文档或路由 | 用途 |
|---|---|
| `sample_data/duct_checklists_sample.json` | 同时提供拟合、校准、回放和当班的样例 |
| `GET /api/ductwatch/overview` | 默认额度和样例处置 |
| `POST /api/ductwatch/run` | 用 `capacity` 和 `strategy` 调整派单，也可同时提供 `records` 与 `as_of` |
| `GET /api/ductwatch/stages/<环节>` | 样例的分环节核对，可传相同额度、策略 |

导入 JSON 对象时 `records` 为 1–2500 条单据，`as_of` 为整数工日；默认第 96 日。额度接受 1–60，策略接受 `balanced` 或 `focus`。入站异常保留于第一环节。整批缺少成熟窗口时响应 422 并给出原因。

```sh
docker compose exec -T app python -m ductwatch.entry evaluate --input sample_data/duct_checklists_sample.json --capacity 9
```

在网页筛选单号、作业区或原因，点击结果中的单号查看完整字段与处置证据。下载 JSON 可检视结果、对照原始资料摘要和模型特征版本。

## 同单同版双抄表

收到同一单号同一版次的两份抄表时，在 `POST /api/ductwatch/run` 请求体加 `"dual_readings": true`（CLI 用 `--dual`）。历史窗换算后仍冲突的单据照旧隔离、不参训；当班窗的两份实测并行预测，任一触发暂停即停，资格或工位需求不一致转人工，工位紧张时仅两套读数都排上的单才派，其余候补。复标凭证的 `dual_vouchers` 为每份实测保留一行依据。

```sh
docker compose exec -T app python -m ductwatch.entry evaluate --dual \
  --input sample_data/duct_checklists_dual.json --capacity 10
```

双链路与标准链路共用同一冻结特征版本（响应中的 `feature_stamp` 一致），但凭证、处置与工位余额独立核算。换序重算应得到相同的 `run_id`。
