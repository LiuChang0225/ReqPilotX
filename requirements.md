# ReqPilotX 运行环境与依赖

## 单机版

- 使用 Python 3.13 和 Node.js 22.12 或更新版本。本机升级已验证 Python 3.13.15 与 SQLite 3.53.1。
- 单机默认使用 SQLite 和本地对象存储，启动一个持久化 worker。SQLite 由 Python 的 `sqlite3` 提供。用实际启动工作台的解释器检查版本，选用包含 WAL 修复的构建。SQLite 3.51.3 及后续版本包含修复。 [SQLite 官方说明](https://sqlite.org/wal.html#the_wal_reset_bug)
- 原件、证据对象和导出文件保存在应用数据目录。本地数据库为 `${REQPILOT_STORAGE_DIR}/app.db`，开发默认目录是 `prototype/storage`。

在新检出中，用已核对 SQLite 版本的 Python 3.13 创建工作台环境。启动脚本会使用这个环境里的 `pip` 检查和安装依赖。

```bash
cd prototype
python3.13 -c 'import sqlite3, sys; print(sys.version.split()[0], sqlite3.sqlite_version)'
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
./start.sh
```

## 依赖清单与验证

- [应用依赖及固定版本](prototype/requirements.txt)与[服务包声明](apps/server/pyproject.toml)适用于 SQLite 单机和 PostgreSQL 部署。
- [macOS 测试锁](prototype/requirements-test-macos-py313.lock)和 [Linux 测试锁](prototype/requirements-test-linux-py313.lock)固定 Python 3.13 测试环境。按平台选用锁文件。便携 MCP 和 OCR 的附加测试依赖见 [requirements-test.txt](prototype/requirements-test.txt)。
- 模型配置、能力包、知识库和共享部署见[运行说明](docs/deployment/local-native-postgresql.md)。共享部署继续使用 PostgreSQL。

## 已有数据迁移与升级

- 从本机 PostgreSQL 迁移时，先暂停或完成任务，并停下原工作台的 API 和 worker。按[迁移说明](docs/deployment/local-native-postgresql.md#复制已有-postgresql-本地工作台)复制到新 SQLite 目录。保留源数据库和对象目录以便回退。
- 更新已有 SQLite 工作台时，先备份数据库和本地对象，再用副本核对原件、暂停任务和同版 Excel。验证新解释器后，排空并重启 API 和 worker。单独更新系统的 `sqlite3` 命令不会更改工作台的 Python 运行环境。
