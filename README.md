# 持久卷块校验与局部修复台

离线 SQLite 模拟器；登记卷和校验清单、观测损坏块、登记健康副本、
生成局部修复工单并复验。未校验和受损的区段不会被报告为可读。

```bash
python -m volume_scrub register --fixture fixtures/register-normal.json --db demo.sqlite
python -m volume_scrub scrub --fixture fixtures/scrub-normal.json --db demo.sqlite
python -m volume_scrub replica --fixture fixtures/replica-normal.json --db demo.sqlite
python -m volume_scrub repair --fixture fixtures/repair-normal.json --db demo.sqlite
python -m volume_scrub verify --fixture fixtures/verify-normal.json --db demo.sqlite
python -m unittest discover -s tests -v
```

事件 ID 提供同载荷幂等；证据和决策留在 SQLite，便于回读。

## 路径故障诊断

一次摘要失败可能来自块本身，也可能来自读它的链路。`contract` 入口登记
故障诊断合同——有限组件（至多 4 个）、每条副本/探测路径经过的组件（至多
4 条路径）和可信故障集合（至多 4 个）；故障集合是合同的可信前提，不是
系统已查明的硬件事实。合成观测模型为：当且仅当路径与坏组件相交时，`probe`
返回摘要不符。探测是离线特权诊断，不向业务交付块内容，允许在被隔离路径上
取校验结果；正常修复选源仍受隔离约束。

```bash
python -m volume_scrub contract       # 登记合同（每块一个可信前提）
python -m volume_scrub probe          # 落库真实探测回执，只按回执缩小可能故障
python -m volume_scrub diagnose       # 保守/精确两合同：预算内可执行探测树
python -m volume_scrub apply-isolation # 有证据的原子隔离替换，禁止清空再补
```

- 只有已落库的真实探测结果能缩小仍可能的故障集合，假设身份不会成为运行
  输入；没有任何故障集合能解释的回执使该块转为 `model_not_covered`，先
  阻断全部路径再要求重新定义合同。
- 保守合同允许零追加探测：直接隔离节点 A，r1/r2 同时停用；精确合同在
  至多两次追加探测预算内寻找探测树，使每个观察叶子中的故障情形允许同一
  份最大安全供数集合；预算内不存在这样的树时明确保留歧义，不靠多数健康
  标签强猜故障组件。
- 隔离是单行 UPSERT 的原子状态替换，不存在先清空旧隔离的空窗。`replica`
  的 healthy 标签不再单独决定供数：`replica.source` 和已 prepared 工单的
  finish 复验都消费当前路径资格（代次、模型覆盖、隔离与仍可能故障）。
  旧 healthy 记录、旧探测成功或重放隔离回执均不能让已隔离路径重新供数；
  历史探测和失败工单保留不删。

合成模型范围：至多四组件、四故障集合、四路径和两次追加探测；不实现真实
设备驱动，也不宣称解决未知故障。

