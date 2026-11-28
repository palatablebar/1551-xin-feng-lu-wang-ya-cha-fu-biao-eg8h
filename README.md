# 新风滤网压差复标

楼宇机电巡检员用这套工作台处理新风滤网残差归因与现场复标。进入工作台可调整本班复核额度，查看每张新风机组的预测、命中规则和处置，导出单班可复算记录。

## 本地运行

```sh
docker compose up -d --build
```

访问 `http://127.0.0.1:18650`。样例是可复算的模拟班次，涵盖正常历史、较迟回执、最新冲突版、缺测单和临时分区。

```sh
docker compose exec -T app python -m ductwatch.entry evaluate --capacity 8 --strategy focus
docker compose exec -T app python -m ductwatch.entry evaluate --dual --input sample_data/duct_checklists_dual.json
docker compose exec -T app pytest -q
docker compose down --remove-orphans
```

同单同版收到两份抄表时，以 `dual_readings: true`（或 `--dual`）启用双抄表链路：历史冲突单不参训，当班两份实测并行预测，任一暂停即停、资格或工位分歧转人工、两套都排上才派，凭证保留两份依据。

[字段和时间窗](docs/SPEC.md) · [模块与回归表](docs/DEPTH.md) · [HTTP 与自备数据](docs/RUNBOOK.md)
