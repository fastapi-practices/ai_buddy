# /// script
# requires-python = ">=3.12"
# dependencies = [
#     "psycopg[binary]==3.2.10",
#     "python-dotenv>=1.2",
#     "sqlparse>=0.6.1",
# ]
# ///

import argparse
import os
import sys

from pathlib import Path

import psycopg
import sqlparse

from dotenv import dotenv_values
from psycopg.conninfo import make_conninfo

PLUGIN_DIR = Path(__file__).resolve().parents[1]
SQL_DIR = PLUGIN_DIR / 'sql' / 'postgresql' / 'test_data'
MODES = ('auto', 'snow')
RESOURCES = ('permission', 'mcp', 'assistant', 'expert', 'quick_phrase', 'subagent')


def _database_url(url: str | None) -> str:
    """优先使用指定的测试库，未指定时读取后端开发环境配置"""
    backend = PLUGIN_DIR.parents[1]
    installed = backend.name == 'backend' and PLUGIN_DIR.parent.name == 'plugin'
    config = {**(dotenv_values(backend / '.env') if installed else {}), **os.environ}
    if url is None:
        url = config.get('TEST_DATABASE_URL')
    if url is not None:
        if not url.strip():
            raise SystemExit('测试库连接串不能为空')
        return url.strip()
    if config.get('ENVIRONMENT') != 'dev' or not config.get('DATABASE_HOST') or not config.get('DATABASE_USER'):
        raise SystemExit('未找到后端开发环境数据库配置，请用 TEST_DATABASE_URL 或 --database-url 指定测试库')
    return make_conninfo(
        host=config['DATABASE_HOST'],
        port=config.get('DATABASE_PORT', '5432'),
        user=config['DATABASE_USER'],
        password=config.get('DATABASE_PASSWORD'),
        dbname=config.get('DATABASE_SCHEMA', 'fba'),
    )


def _select_mode() -> str:
    """交互选择测试库的主键模式"""
    print('请选择主键模式\n  1. auto（自增主键）\n  2. snow（雪花主键）')
    while True:
        choice = input('输入序号或模式名 [1/2/auto/snow] > ').strip().lower()
        if choice in ('1', '2'):
            return MODES[int(choice) - 1]
        if choice in MODES:
            return choice
        print('选择无效，请重新输入')


def main() -> None:
    """在同一事务内导入 AI Buddy 测试数据"""
    parser = argparse.ArgumentParser(
        prog=f'uv run {sys.argv[0]}',
        description='导入 AI Buddy 测试数据，省略主键模式时交互选择',
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('mode', nargs='?', choices=MODES, help='主键模式')
    modes.add_argument('-m', '--mode', dest='pk_mode', choices=MODES, help='主键模式')
    parser.add_argument('--database-url', help='PostgreSQL 测试库连接串，默认读取 TEST_DATABASE_URL 或后端开发环境配置')
    args = parser.parse_args()
    mode = args.mode or args.pk_mode or _select_mode()
    prefix = 'init_' if mode == 'auto' else 'init_snowflake_'
    files = [SQL_DIR / mode / f'{prefix}{name}.sql' for name in RESOURCES]
    for path in files:
        if not path.is_file():
            parser.error(f'缺少测试数据脚本 {path}')

    stage = '连接测试库'
    try:
        with psycopg.connect(_database_url(args.database_url)) as db:
            stage = '检查主键模式'
            tables = [f'ai_buddy_{name}' for name in RESOURCES if name != 'permission']
            tables.extend(['ai_buddy_permission_profile', 'ai_buddy_permission_rule'])
            mismatches = db.execute(
                'select name from unnest(%s::text[]) as t(name) '
                "where (pg_get_serial_sequence(name, 'id') is not null) <> %s",
                (tables, mode == 'auto'),
            ).fetchall()
            if mismatches:
                parser.error(f'{mismatches[0][0]} 的主键模式与 {mode} 不符，请检查目标库和所选模式')
            print(f'正在向 {db.info.dbname} 导入 {mode} 测试数据')
            for path in files:
                stage = path.name
                print(f'执行 {path.name}')
                statements = sqlparse.split(path.read_text(encoding='utf-8'))
                if not statements:
                    raise SystemExit(f'测试数据脚本为空，已取消导入 {path.name}')
                for statement in statements:
                    db.execute(statement)
            stage = '提交事务'
    except psycopg.Error as exc:
        reason = exc.diag.message_primary or '请检查数据库连接配置和访问权限'
        raise SystemExit(f'{stage}失败，{reason}') from None
    except (OSError, UnicodeError) as exc:
        raise SystemExit(f'读取 {stage} 失败，{exc}') from None
    print('AI Buddy 测试数据导入完成')


if __name__ == '__main__':
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit('已取消导入') from None
