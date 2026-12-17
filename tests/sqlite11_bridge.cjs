// 每次使用隔离的 SQLite10 合成卷，复制升级后以真实 FastAPI 校验表单和生成页面数据。
const {execFileSync} = require('node:child_process');
const {existsSync} = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname,'..');
const venv = path.join(root,'.venv/bin/python');
module.exports = (edits={}) => JSON.parse(execFileSync(process.env.PYTHON || (existsSync(venv)?venv:'python3'),
  ['tests/sqlite11_bridge.py'], {cwd:root, input:JSON.stringify(edits), encoding:'utf8'}));
