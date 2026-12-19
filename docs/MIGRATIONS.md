# 数据库迁移

主应用使用 Alembic 管理 PostgreSQL 结构。给本地环境配置独立的 `DATABASE_URL`，在仓库根目录运行以下命令。前三条查看状态，最后一条会修改选中的数据库。

```bash
uv run alembic heads
uv run alembic current
uv run alembic history
uv run alembic upgrade head
```

## 新库与已有库

- [迁移入口](../alembic/env.py) 在目标库完全没有表时，按当前 ORM 的 metadata 一次性建表，执行列出的合约初始数据和锚定代码处理，再写入唯一的 head。空库不会顺序重放全部历史 revision。
- 已有库从自身版本执行增量 revision，包括其中的数据迁移。不要用手工 stamp 或重跑初始基线跳过已有库的迁移。
- [应用初始化](../src/finance_analysis/database/bootstrap.py) 在首次构建 `DatabaseManager` 时先执行升级，再检查默认管理员并写入量化参考数据。单独执行 Alembic 不会运行这两项应用初始化。

## 修改结构

1. 修改对应 ORM 并新建增量 revision，保留已发布的迁移历史。用 `uv run alembic heads` 确认最终只有一个 head。
2. 如果新增数据迁移还负责新库必需的初始数据，检查空库建表路径是否也需要调用相同的初始化逻辑。只清理旧数据的 revision 无需在空库重放。
3. 在隔离的测试数据库验证全新建库与从上一版本升级两条路径，检查表、约束、默认值和必要数据。涉及不可逆清理时，在 revision 内说明数据范围和回退边界。

生产发布顺序和恢复方法见[部署说明](deployment.md)。
