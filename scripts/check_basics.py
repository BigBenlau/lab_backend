"""僅語法/匯入/契約欄位/設定一致性；不啟動服務、不做功能或安全驗收。"""
from pathlib import Path
import argparse
import ast
import importlib
import json
import re
import subprocess
import sys
import sqlite3
import tomllib
import yaml

ROOT = Path(__file__).resolve().parents[1]
argparse.ArgumentParser(description=__doc__).parse_args()
from sync_contracts import sync
# 檢查只比對，不改檔；需要更新契約時明確執行sync_contracts.py。
specs = sync(check=True)
sys.path.insert(0, str(ROOT))
assert sys.version_info[:2] == (3, 14), '請使用 Python 3.14'
assert sqlite3.sqlite_version_info >= (3, 37, 0), 'SQLite 需支援 STRICT 表'
for source in (ROOT / 'lab_backend').glob('*.py'):
    ast.parse(source.read_text(), filename=str(source))
    importlib.import_module('lab_backend.' + source.stem)
ast.parse(Path(__file__).read_text())
tomllib.loads((ROOT / 'pyproject.toml').read_text())

from lab_backend.models import ALL_MODELS, MODELS, FILES, IMAGE_TYPES, MEMBER_ROLES
from lab_backend.store import TABLES, columns, field_type
for model in ALL_MODELS.values():
    model.model_json_schema()
assert len(FILES) == 5 and sum(len(columns(key)) for key in FILES) == 46
assert all('publishState' not in model.model_fields and 'publishedAt' not in model.model_fields for model in MODELS.values())
assert not {'slug', 'sourceUrl', 'affiliation'} & MODELS['people'].model_fields.keys()
assert 'slug' not in MODELS['publications'].model_fields

# sync已建立並比對兩份契約，不重建app或再次寫入相同文件。
public, admin = specs['public'], specs['admin']
assert not any('/admin/' in p or '/auth/' in p for p in public['paths'])
assert '/api/v1/public/home' in public['paths']
assert '/api/v1/admin/content/{resource}' in admin['paths']
assert sum(len(operations) * (len(MODELS) if '{resource}' in path else 1)
           for path, operations in admin['paths'].items()) == 27
for name, contract, count in [('public', public, 4), ('admin', admin, 19)]:
    assert sum(len(operations) for operations in contract['paths'].values()) == count
    for operations in contract['paths'].values():
        for operation in operations.values():
            # 不允許管理回應退回無型別的 {}，或誤用包含原始輸入的框架錯誤模型。
            for code, response in operation['responses'].items():
                if operation.get('operationId','').startswith('media_file_') and code == '200':
                    assert 'application/pdf' in response['content']
                    assert all(m['schema'].get('format') == 'binary' for m in response['content'].values())
                    continue
                shape = response['content']['application/json']['schema']
                assert shape, '每個回應都必須有明確 JSON schema'
                if code == '422':
                    assert shape == {'$ref': '#/components/schemas/' + ('AdminError' if name == 'admin' else 'ApiError')}
expected_paths = {'/api/v1/public/' + name for name in ('home', 'people', 'people/{person_id}', 'publications')}
assert set(public['paths']) == expected_paths, '公開僅保留四個頁面端點'
for route in public['paths'].values():
    assert set(route) == {'get'}
assert set(public['components']['schemas']['Home']['properties']) == {'assets'}
# 核对公开输出及管理输入与 SQLite11 的差异，防止把可空的返回字段误标为可省略。
outputs = public['components']['schemas']
for name, schema in outputs.items():
    if name != 'ApiError':
        assert set(schema['required']) == set(schema['properties']), name
photo = outputs['AssetMetadata']['properties']
assert set(photo['mimeType']['enum']) == set(IMAGE_TYPES)
assert photo['purpose']['const'] == 'group_photo'
for name in ('PersonSummary', 'PublicPerson'):
    fields = outputs[name]['properties']
    assert all(fields[key]['readOnly'] for key in ('name', 'title', 'status'))
    assert set(fields['title']['enum']) == set(MEMBER_ROLES.values())
management = admin['components']['schemas']
# 公开预览也使用 Author 和 AssetMetadata，生成器会区分写入与读取模型。
input_models = {'people': 'Person', 'assets': 'Asset-Input', 'publications': 'Publication-Input'}
for resource, schema in input_models.items():
    assert set(management[schema]['properties']) == set(columns(resource, private=False))
assert set(management['UserInfo']['properties']) == set(columns('users')) - {'passwordHash'}
for name in ('ContentRecord', 'ListedRecord', 'UserInfo'):
    assert management[name]['properties']['version']['readOnly']
for name in ('Edit', 'Access'):
    assert 'version' in management[name]['required']
    assert not management[name]['properties']['version'].get('readOnly')
assert 'fileSize' in management['ListedRecord']['required']
assert set(public['components']['schemas']['PersonDetail']['properties']) == {'person', 'publications'}
assert 'publicationIds' not in public['components']['schemas']['PersonSummary']['properties']
assert set(public['components']['schemas']['PersonSummary']['properties']) == {
    'id', 'name', 'englishName', 'title', 'status', 'portrait', 'alumniSince'}
assert public['components']['schemas']['PersonSummary']['properties']['portrait']['anyOf'][0]['type'] == 'string'
assert 'title' not in admin['components']['schemas']['Person']['properties']
assert 'role' in admin['components']['schemas']['Person']['required']
assert set(management['AssetMetadata-Input']['properties']) == {'mimeType','purpose','caption','takenAt'}
assert all('alt' not in shape.get('properties', {}) for contract in (admin,public)
           for shape in contract['components']['schemas'].values())
for path in ('admin_frontend/admin/index.html','admin_frontend/admin/app.js','public_frontend/dist/lab.html',
             'public_frontend/dist/lab.js','public_frontend/dist/api.js'):
    assert not re.search(r"""\balt\s*=|\.alt\b|['"`]alt['"`]""", (ROOT / path).read_text()), path
identity = admin['components']['schemas']['Person']['properties']['role']
assert len(identity['enum']) == 7 and 'memberships' not in admin['components']['schemas']['Person']['properties']
assert '/api/v1/admin/schema' not in admin['paths']
assert set(admin['components']['schemas']['DashboardCounts']['properties']) == {
    'members', 'alumni', 'publications', 'images'}
assert 'paperLinks' in admin['components']['schemas']['CreateContent']['properties']
assert 'paperLinks' not in admin['components']['schemas']['Edit']['properties']
assert '/api/v1/admin/trash/{id}/restore' in admin['paths']
assert 'englishName' in public['components']['schemas']['PersonSummary']['properties']
for model in ('PersonSummary', 'PublicPerson'):
    assert 'alumniSince' in public['components']['schemas'][model]['properties']
    assert 'alumniSince' in public['components']['schemas'][model]['required']
assert 'alumniSince' not in admin['components']['schemas']['Person']['required']
assert MODELS['people'].model_fields['alumniSince'].default is None
assert 'graduationDate' not in MODELS['people'].model_fields
assert not {'preferredName', 'slug', 'createdAt', 'updatedAt', 'affiliation', 'publicationIds'} & public['components']['schemas']['PublicPerson']['properties'].keys()
assert set(public['components']['schemas']['PublicPublication']['properties']) == {
    'id', 'title', 'year', 'type', 'venueName', 'venueShortName', 'tags', 'authors', 'pdfPath', 'sourceUrl'}
# 不再运行时下载整份 Schema。编译检查会发现管理页与后端年月规则不一致。
month_pattern = admin['components']['schemas']['Person']['properties']['alumniSince']['anyOf'][0]['pattern']
assert f"pattern:'{month_pattern}'" in (ROOT / 'admin_frontend/admin/app.js').read_text()
assert photo['takenAt']['anyOf'][0]['pattern'] == month_pattern
for schema in management.values():
    if schema.get('title') == 'AssetMetadata':
        assert schema['properties']['takenAt']['anyOf'][0]['pattern'] == month_pattern
from lab_backend.models import Home, PersonSummary, PersonDetail, PublicPublication
samples = json.loads((ROOT / 'docs/public-api.samples.json').read_text())
Home.model_validate(samples['/api/v1/public/home'])
PersonDetail.model_validate(samples['/api/v1/public/people/member-example'])
for person in samples['/api/v1/public/people']:
    PersonSummary.model_validate(person)
for paper in samples['/api/v1/public/publications']:
    PublicPublication.model_validate(paper)
assert set(admin['components']['schemas']['Access']['properties']) == {'active', 'version'}
assert not any('/umpass/' in path for path in admin['paths'])
assert not any('enrollment' in path or 'reauthenticate' in path for path in admin['paths'])
assert set(admin['components']['schemas']['Credentials']['properties']) == {'login', 'password'}
assert set(admin['components']['schemas']['Identity']['properties']) == {'user', 'csrf', 'expiresIn'}
for model, field in [('ChangePassword', 'newPassword'), ('NewLocalUser', 'password')]:
    definition = admin['components']['schemas'][model]['properties'][field]
    assert (definition['minLength'], definition['maxLength']) == (8, 128)
for path, methods in admin['paths'].items():
    for method, operation in methods.items():
        for status, response in operation['responses'].items():
            if status.startswith('2'):
                assert 'X-Lab-Time' in response['headers']
                assert ('X-Session-Expires-In' in response['headers']) == path.startswith('/api/v1/admin/')
        if 'requestBody' not in operation:
            continue
        allowed = {'application/json'}
        if '/content/' in path and method in ('post', 'put'):
            allowed.add('multipart/form-data')
            assert 'X-File-Size' in operation['responses']['201' if method == 'post' else '200']['headers']
        assert set(operation['requestBody']['content']) == allowed
resource_parameter = next(p for p in admin['paths']['/api/v1/admin/content/{resource}']['get']['parameters'] if p['name'] == 'resource')
assert set(resource_parameter['schema']['enum']) == set(MODELS), '路徑資源白名單須與內容模型一致'
assert set(admin['components']['schemas']['Edit']['required']) == {'data', 'version'}
assert set(admin['components']['schemas']['ContentRecord']['properties']) == {'data', 'version', 'created', 'updated'}
assert set(admin['components']['schemas']['UserInfo']['properties']) == {'id', 'displayName', 'login', 'active', 'version', 'createdAt'}
assert set(admin['components']['schemas']['CreateContent']['properties']['data']['anyOf'][i]['$ref'].split('/')[-1]
           for i in range(3)) == set(input_models.values())
# 管理契約表也是功能清單：新增 HTTP 操作時必須補上 UI 對應入口。
documented = {(method.lower(), path) for method, path in re.findall(
    r'^\| (GET|POST|PUT|PATCH|DELETE) (/api/v1/(?:admin|auth)/[^ ]+) \|', (ROOT / 'docs/API.md').read_text(), re.M)}
assert documented == {(method, path) for path, operations in admin['paths'].items() for method in operations}, '管理 API／介面對應表過期'
documented_public = set(re.findall(r'^\| GET (/api/v1/public/[^ ]+) \|', (ROOT / 'docs/API.md').read_text(), re.M))
assert documented_public == set(public['paths']), '公開 API 清單過期'

# 資料字典逐表列出真實欄位；修改模型時不得只更新 OpenAPI 而漏改 SQLite 文件。
dictionary = (ROOT / 'docs/DATABASE.md').read_text()
assert set(re.findall(r'^### (\w+)$', dictionary, re.M)) == set(TABLES.values())
for resource in ALL_MODELS:
    section = re.search(rf'^### {TABLES[resource]}\n(.*?)(?=^##|\Z)', dictionary, re.S | re.M).group(1)
    rows = re.findall(r'^\| `(\w+)` \| ([^|]+) \| ([^|]+) \|', section, re.M)
    expected = columns(resource)
    assert [row[0] for row in rows] == expected, f'{resource} 的資料字典欄位過期'
    for key, sql_type, nullable in rows:
        kind, null = field_type(resource, key)
        expected_type = 'INTEGER' if kind in ('integer', 'boolean') else 'REAL' if kind == 'number' else 'TEXT'
        assert sql_type.startswith(expected_type) and nullable.startswith('是' if null else '否')

compose = yaml.safe_load((ROOT / 'deploy/compose.yml').read_text())
services = compose['services']
assert set(services) == {'gateway', 'public-api', 'admin-api', 'tools'}
for name, service in services.items():
    assert service['read_only'] and service['cap_drop'] == ['ALL']
    assert service['user'] == '10001:10001'
    for mount in service['tmpfs']:
        assert mount.startswith('/tmp:') and 'size=' in mount and 'nosuid' in mount
    if name != 'gateway':
        assert not service.get('ports')
public_mounts = services['public-api']['volumes']
assert {v['target'] for v in public_mounts} == {'/data/content'}
assert all(v['read_only'] for v in public_mounts)
assert public_mounts[0]['volume'] == {'subpath': 'content', 'nocopy': True}
assert public_mounts[0]['type'] == 'volume' and public_mounts[0]['source'] == 'lab_data'
assert services['admin-api']['volumes'] == services['tools']['volumes'] == [
    {'type': 'volume', 'source': 'lab_data', 'target': '/data'}]
assert compose['volumes'] == {'lab_data': {'driver': 'local'}}
assert services['tools']['profiles'] == ['maintenance']
assert services['tools']['healthcheck'] == {'disable': True}
assert set(services['tools']['networks']) == {'frontend_net', 'admin_net'}
assert all('docker.sock' not in str(service) for service in services.values())
assert all('/data' not in v['target'] for v in services['gateway']['volumes'])
assert services['admin-api']['command'].count('1') == 1
assert services['admin-api']['environment']['LAB_DEV'] == 'false'
assert services['admin-api']['environment']['LAB_HTTP_TEST'] == 'false'
assert not set(services['public-api']['networks']) & set(services['admin-api']['networks'])
assert set(services['public-api']['networks']) == {'frontend_net'}
assert set(services['admin-api']['networks']) == {'admin_net'}
assert set(services['gateway']['networks']) == {'edge', 'frontend_net', 'admin_net'}
assert services['gateway']['ports'] == ['0.0.0.0:80:8080', '0.0.0.0:443:8443', '0.0.0.0:27182:27182']
assert 'LAB_ADMIN_ORIGIN' not in str(services) and 'ADMIN_HOST' not in str(services)
assert not services['gateway'].get('depends_on')
assert compose['networks']['frontend_net']['internal'] is True
assert services['public-api']['networks']['frontend_net']['aliases'] == ['lab-public-api']
nginx = (ROOT / 'deploy/nginx.conf.template').read_text()
# 站点只共用监听端口与证书，个人站不能访问实验室数据、后端或管理静态文件。
common, proxy, personal, admin_proxy = nginx.split('    server {')
assert 'admin-api' not in common + proxy + personal and '/srv/admin' not in proxy + personal
assert 'server_name www.ye.wang;' in personal and 'include /tmp/personal-transport.conf;' in personal
assert 'root /srv/personal;' in personal and 'location / { return 404; }' in personal
assert 'disable_symlinks on;' in personal and 'if ($request_method !~ ^(GET|HEAD)$)' in personal
assert not any(token in personal for token in ('proxy_pass', 'alias ', '/srv/public', '/srv/code'))
assert '/srv/personal' not in proxy + admin_proxy
# 只允许管理页访问经会话校验的图片和官网预览程序，禁止直接访问配置、PDF 和公开 API。
assert 'lab-public-api' not in admin_proxy and admin_proxy.count('/srv/public') == 1
preview = admin_proxy.split(r'location ~* ^/assets/.+\.(svg|png|jpe?g|webp)$ {', 1)[1].split('\n        }', 1)[0]
assert 'root /srv/public;' in preview and 'disable_symlinks on;' in preview and 'try_files $uri =404;' in preview
assert 'auth_request /_profile_session;' in preview
for section, filename in [('location = /preview/lab.html', 'preview.html'),
                          (r'location ~ ^/preview/(lab\.js|api\.js|lab\.css|gold\.css)$', '$1')]:
    preview_code = admin_proxy.split(section, 1)[1].split('\n        }', 1)[0]
    assert 'auth_request /_profile_session;' in preview_code and f'alias /srv/code/{filename};' in preview_code
assert 'if ($request_method !~ ^(GET|HEAD)$) { return 405; }' in preview
# PDF 识别依赖仅供已登录的管理端读取，不能借此访问公开数据卷或代理额外接口。
reader = admin_proxy.split('location ^~ /pdfjs/ {', 1)[1].split('\n        }', 1)[0]
assert '/pdfjs/' not in common + proxy + personal
assert 'auth_request /_profile_session;' in reader and 'root /srv/admin;' in reader
assert 'try_files $uri =404;' in reader and 'proxy_pass' not in reader and 'GET|HEAD' in reader
gate = admin_proxy.split('location = /_profile_session {', 1)[1].split('\n        }', 1)[0]
assert 'internal;' in gate and 'proxy_pass http://$admin_upstream/api/v1/auth/session;' in gate
assert 'proxy_set_header Cookie $http_cookie;' in gate and 'proxy_pass_request_body off;' in gate
assert 'include /tmp/public-transport.conf;' in proxy
assert 'include /tmp/admin-transport.conf;' in admin_proxy
assert '${HTTPS_REDIRECT_INCLUDE}' in common
redirect = (ROOT / 'deploy/https-redirect.conf').read_text()
assert 'listen 8080 default_server;' in redirect and 'return 301 https://$public_redirect_host$request_uri;' in redirect
assert 'if ($request_method !~ ^(GET|HEAD)$) { return 400; }' in redirect
assert 'if ($public_redirect_host = "") { return 400; }' in redirect
for side in ('public', 'admin'):
    assert f'map $host ${side}_redirect_host {{\n    default "";\n    include /tmp/{side}-names.map;' in redirect
assert not re.search(r'^\s*(proxy_pass|root|alias|try_files|ssl_certificate)\b', redirect, re.M)
assert 'resolver 127.0.0.11' in nginx and 'proxy_pass http://$admin_upstream' in nginx
assert 'X-Real-IP $remote_addr' in nginx
assert 'map $scheme $hsts { https "max-age=31536000"; default ""; }' in nginx
assert 'add_header Strict-Transport-Security $hsts always;' in nginx
assert 'server_name _;' in admin_proxy
assert 'ADMIN_HOST' not in nginx and 'return 444' not in nginx and 'return 421' not in nginx
assert 'set_real_ip_from' not in nginx and 'real_ip_header' not in nginx
assert not re.search(r'^\s*(allow|deny|satisfy)\s', nginx, re.M), '來源 IP 僅由 Cloud 防火牆管理'
assert 'admin-allowlist' not in nginx and 'limit_req zone=login_rate' in nginx
assert 'location ~ ^/api/v1/(auth|admin)/' in nginx and 'location /api/ { return 404; }' in nginx
assert 'client_max_body_size 256k;' in admin_proxy and 'client_max_body_size 11m;' in admin_proxy
assert 'proxy_request_buffering off;' in admin_proxy and '11m;' not in proxy
assert services['gateway']['environment'] == {'LAB_HTTP_TEST': 'false'}
assert services['gateway']['environment']['LAB_HTTP_TEST'] == 'false'
stream = (ROOT / 'deploy/acme-stream.conf').read_text()
assert 'listen 8443;' in stream and 'ssl_preread on;' in stream
assert re.search(r'~\^acme-tls/1\$\s+127\.0\.0\.1:8445;', stream)
assert re.search(r'default\s+127\.0\.0\.1:8444;', stream)
assert 'listen 127.0.0.1:8445 proxy_protocol;' in stream and 'set $validator lab-tls-validation:8443;' in stream
assert 'limit_req_zone $public_client zone=public_api:' in common
entrypoint = (ROOT / 'deploy/gateway-entrypoint.sh').read_text()
assert 'ADMIN_ALLOW_CIDRS' not in entrypoint and 'nginx -t -c /tmp/nginx.conf' in entrypoint
assert 'write_transport /tmp/admin-transport.conf "$admin_port" /run/tls' in entrypoint
assert 'write_transport /tmp/public-transport.conf "$public_listener" /run/public-tls' in entrypoint

# 官網只讀 public 子目錄；API 路徑白名單不得擴張到管理或探測端點。
web = services['gateway']
assert web['build'] == {'context': '..', 'dockerfile': 'deploy/Dockerfile.gateway'}
assert all(service['build']['context'] == '..' for service in services.values())
subprocess.run(['sh', str(ROOT / 'deploy/lab.sh'), 'check-web'], check=True)
personal_files = {'personal_frontend/dist/' + name for name in (
    'index.html', 'styles.css', 'robots.txt', 'sitemap.xml', 'assets/kanye-ye-wang.jpg',
    'assets/fonts/fonts.css', 'assets/fonts/Bitter-OFL.txt', 'assets/fonts/Montserrat-OFL.txt',
    'assets/fonts/bitter-latin.woff2', 'assets/fonts/bitter-latin-ext.woff2',
    'assets/fonts/montserrat-latin.woff2', 'assets/fonts/montserrat-latin-ext.woff2')}
lab_command = (ROOT / 'deploy/lab.sh').read_text()
assert all(name in lab_command for name in personal_files)
# 模板的静态路径也是白名单。避免文件已入镜像，但换了文件名后网页请求仍返回 404。
personal_routes = [re.compile(pattern) for pattern in re.findall(r'location ~ (\S+)', personal)]
for path in personal_files:
    url = path.removeprefix('personal_frontend/dist')
    assert any(route.fullmatch(url) for route in personal_routes), f'个人站路径未匹配：{url}'
for url in ('/api/home', '/api/v1/auth/session', '/data/site.json', '/app.js', '/lab.js', '/assets/papers/file.pdf'):
    assert not any(route.fullmatch(url) for route in personal_routes)
for file in ('index.html', 'robots.txt', 'sitemap.xml'):
    assert 'https://www.ye.wang/' in (ROOT / 'personal_frontend/dist' / file).read_text()
if (ROOT / '.git').exists():
    # 僅在 Git 工作目錄檢查索引，阻止「本機有檔案、clone 卻只有 gitlink」再次漏檢。
    entries = subprocess.check_output(['git', 'ls-files', '--stage', '--', 'public_frontend', 'personal_frontend'], cwd=ROOT, text=True)
    tracked = {}
    for entry in entries.splitlines():
        metadata, path = entry.split('\t', 1)
        mode, _, stage = metadata.split()
        assert stage == '0' and mode != '160000', 'public_frontend仍為gitlink或有未解衝突，不能從Git取得完整官網'
        tracked[path] = mode
    for path in personal_files:
        assert tracked.get(path) in ('100644', '100755'), f'个人站文件未纳入 Git 索引：{path}'
    for name in ('dist/lab.html', 'dist/lab.js', 'dist/api.js', 'dist/lab.css', 'dist/gold.css', 'contracts/public-api.d.ts'):
        assert tracked.get('public_frontend/' + name) in ('100644', '100755'), f'官網必要檔案尚未納入Git索引：{name}'
    assert not any(path.startswith(('public_frontend/dist/data/', 'public_frontend/dist/assets/')) or Path(path).name == 'lab.json'
                   for path in tracked), '初始化內容不得納入官網程式版本'
assert web['volumes'][0] == {'type': 'volume', 'source': 'lab_data', 'target': '/srv/public',
                             'read_only': True, 'volume': {'subpath': 'public', 'nocopy': True}}
assert all(v['read_only'] for v in web['volumes'])
for key in ('home', 'people', 'publications'):
    assert f'/api/{key} /api/v1/public/{key};' in common
assert '/api/v1/admin/' not in proxy and '/api/v1/auth/' not in proxy
assert '/api/schemaVersion' not in proxy and '/api/lab' not in proxy and '/api/assets' not in proxy
assert '/api/v1/public/people/$person_id;' in common
assert 'if ($public_path = "") { return 404; }' in proxy
assert 'if ($request_method != GET)' in proxy and 'proxy_cache off;' in common
assert 'location = /data/site.json { alias /srv/public/site.json; }' in proxy
assert 'disable_symlinks on;' in proxy and 'location / { return 404; }' in proxy
assert 'set_real_ip_from' not in proxy and 'real_ip_header' not in proxy
assert 'proxy_set_header Cookie "";' in proxy and 'proxy_set_header Authorization "";' in proxy
assert 'proxy_hide_header Set-Cookie;' in proxy
# 普通管理代理沿用浏览器 Cookie，只有不转发其他请求头的内部鉴权子请求需要显式带上 Cookie。
assert 'proxy_set_header Cookie' not in admin_proxy.replace(gate, '') and 'proxy_hide_header Set-Cookie' not in admin_proxy
assert 'proxy_pass_request_headers off;' in gate and 'proxy_method GET;' in gate
assert 'proxy_set_header Host $http_host;' in admin_proxy
assert '${PUBLIC_LISTEN_PORT} "default-src' in common
assert 'client_max_body_size 1k;' in proxy and 'client_max_body_size 256k;' in admin_proxy
assert web['volumes'][1:] == [
    {'type': 'bind', 'source': '../secrets/tls', 'target': '/run/tls', 'read_only': True, 'bind': {'create_host_path': False}},
    {'type': 'bind', 'source': '../secrets/public-tls', 'target': '/run/public-tls', 'read_only': True, 'bind': {'create_host_path': False}}]

# 保留 !override 標記來檢查取代語意，不以普通清單假裝 Compose 已合併成功。
# 真實 Compose 合併、Nginx 解析與端口可達性仍須在部署環境驗證。
class ReplaceList(list):
    """標記必須整份取代的端口／掛載，防止 HTTP 仍依賴 TLS。"""

# DF3 只在明确的活动命令下叠加。原有 HTTP、HTTPS 和恢复模式的断言保持不变。
df3 = yaml.safe_load((ROOT / 'deploy/df3/compose.yml').read_text())
assert set(df3) == {'services', 'networks'} and set(df3['services']) == {'gateway'}
assert df3['networks'] == {'df3_net': {'name': 'df3-ingress', 'internal': True}}
event_gateway = df3['services']['gateway']
assert set(event_gateway) == {'entrypoint', 'command', 'ports', 'networks', 'volumes'}
assert event_gateway['ports'] == ['0.0.0.0:21425:21425'] and event_gateway['networks'] == ['df3_net']
assert event_gateway['volumes'] == [
    {'type': 'bind', 'source': '../maintenance/df3/df3.conf',
     'target': '/etc/nginx/df3.conf', 'read_only': True, 'bind': {'create_host_path': False}}]
assert event_gateway['command'] == ['serve']
launch = event_gateway['entrypoint']
assert launch[:3] == ['/bin/sh', '-eu', '-c'] and launch[4:] == ['df3-gateway']
assert launch[3].count('include /etc/nginx/df3.conf;') == 1
assert 'sh /etc/lab/entrypoint.sh check-config' in launch[3] and 'nginx -t -c /tmp/nginx.conf' in launch[3]
game = (ROOT / 'deploy/df3/nginx.conf').read_text()
assert game.count('listen ') == 1 and 'listen 21425 ssl default_server;' in game
assert 'ssl_certificate /run/public-tls/cert.pem;' in game and 'ssl_certificate_key /run/public-tls/key.pem;' in game
assert 'set $df3_backend df3-app:3000;' in game and 'proxy_pass http://$df3_backend;' in game
assert 'if ($http_host != "__DF3_IP__:21425")' in game and 'wss://__DF3_IP__:21425' in game
# 只向活动站转发分别通过校验的会话与设备 Cookie，不要求两者同时存在。
for key in ('session', 'device'):
    cookie = game.split(f'map $cookie_df3_{key} $df3_{key}_pair {{', 1)[1].split('\n}', 1)[0]
    assert cookie.split() == ['default', '"";', '"~^[a-f0-9]{64}$"', f'"df3_{key}=$cookie_df3_{key}";']
assert 'map "$df3_session_pair:$df3_device_pair" $df3_cookie {' in game
assert 'proxy_set_header Cookie $df3_cookie;' in game
assert 'location = /health { return 404; }' in game and '"/ws:websocket" upgrade;' in game
for key, value in [('Host', '$http_host'), ('Upgrade', '$http_upgrade'), ('Connection', '$df3_connection'),
                   ('X-Real-IP', '$remote_addr'), ('Authorization', '""')]:
    assert f'proxy_set_header {key} {value};' in game
assert not any(token in game for token in ('admin-api', 'public-api', '/srv/', '$http_cookie', 'proxy_set_header Origin'))
subprocess.run(['bash', '-n', str(ROOT / 'deploy/df3/gateway.sh')], check=True)

class ComposeLoader(yaml.SafeLoader):
    """只額外接受專案 HTTP 覆蓋檔使用的 Compose 標記。"""

ComposeLoader.add_constructor('!override', lambda loader, node: ReplaceList(loader.construct_sequence(node, deep=True)))
http_override = yaml.load((ROOT / 'deploy/compose.http.yml').read_text(), Loader=ComposeLoader)
assert set(http_override) == {'services'}
assert set(http_override['services']) == {'admin-api', 'gateway'}
assert 'PUBLIC_HTTP_PORT' not in (ROOT / 'deploy/compose.yml').read_text(), 'HTTP測試端口不得影響正式HTTPS或管理端'
http_services = http_override['services']
assert http_services['admin-api'] == {'environment': {'LAB_HTTP_TEST': 'true'}}
http_gateway = http_services['gateway']
assert set(http_gateway) == {'environment', 'ports', 'volumes'}
assert http_gateway['environment'] == {'LAB_HTTP_TEST': 'true'}
assert isinstance(http_gateway['ports'], ReplaceList) and http_gateway['ports'] == ['0.0.0.0:80:8080', '0.0.0.0:27181:27181']
assert isinstance(http_gateway['volumes'], ReplaceList) and http_gateway['volumes'] == [web['volumes'][0]]
compose_text = (ROOT / 'deploy/compose.yml').read_text() + (ROOT / 'deploy/compose.http.yml').read_text()
assert '${' not in compose_text
recovery_volume = (ROOT / 'deploy/compose.recovery.yml').read_text()
assert 'lab_data: !override' in recovery_volume and 'external: true' in recovery_volume
assert 'name: ${LAB_DATA_VOLUME:?' in recovery_volume
assert recovery_volume.count('${LAB_IMAGE_TAG:?') == 2
assert 'LAB_IMAGE_TAG=demo' in lab_command and '*@sqlite10|*@sqlite11)' in lab_command
assert 'export LAB_DATA_VOLUME LAB_IMAGE_TAG' in lab_command
assert not (ROOT / '.env.example').exists()
assert 'ADMIN_HTTP_PORT' not in (ROOT / 'deploy/compose.yml').read_text()
for config in (common,):
    for name in ('client_body', 'proxy', 'fastcgi', 'uwsgi', 'scgi'):
        assert f'{name}_temp_path /tmp/' in config
    assert 'proxy_max_temp_file_size 0;' in config
# 單一白名單只允許明確程式檔；開放目錄後立即重新排除其內容，防止連帶放行資料。
build_ignore = [line for line in (ROOT / '.dockerignore').read_text().splitlines() if line and not line.startswith('#')]
build_dirs = {'lab_backend', 'scripts', 'admin_frontend', 'admin_frontend/admin', 'deploy',
              'personal_frontend', 'personal_frontend/dist', 'personal_frontend/dist/assets', 'personal_frontend/dist/assets/fonts',
              'public_frontend', 'public_frontend/dist', 'public_frontend/deliverables', 'public_frontend/deliverables/logo'}
build_files = {'public_frontend/deliverables/logo/casino-symbol.svg', 'requirements.lock', 'scripts/convert_media.py', 'scripts/maintenance.py', 'scripts/upgrade_sqlite.py', 'scripts/prepare_initial_data.py', 'deploy/acme-stream.conf', 'deploy/https-redirect.conf',
               'deploy/Dockerfile', 'deploy/Dockerfile.gateway', 'deploy/nginx.conf.template', 'deploy/gateway-entrypoint.sh'}
build_files.update(str(path.relative_to(ROOT)) for path in (ROOT / 'lab_backend').glob('*.py'))
build_files.update('admin_frontend/admin/' + name for name in ('index.html', 'app.js', 'style.css'))
build_files.update('public_frontend/dist/' + name for name in ('lab.html', 'lab.js', 'api.js', 'lab.css', 'gold.css'))
build_files.update(personal_files)
expected_rules = {'**'} | {'!' + path for path in build_files}
for directory in build_dirs:
    expected_rules.update({'!' + directory + '/', directory + '/**'})
    assert build_ignore.index(directory + '/**') == build_ignore.index('!' + directory + '/') + 1
assert build_ignore[0] == '**' and set(build_ignore) == expected_rules
assert len(build_ignore) == len(expected_rules), '共用建置白名單不應有重複規則'
for path in build_files:
    assert (ROOT / path).is_file()
    for parent in Path(path).parents:
        if str(parent) != '.':
            assert build_ignore.index('!' + path) > build_ignore.index(str(parent) + '/**')
for directory in ('public_frontend', 'personal_frontend', 'deploy', 'admin_frontend', 'lab_backend', 'scripts'):
    assert not (ROOT / directory / '.gitignore').exists(), 'Git排除規則統一放在根目錄'
    assert not list((ROOT / directory).glob('*.dockerignore')), '不能以子目錄或Dockerfile專用規則覆蓋根白名單'
gateway_docker = (ROOT / 'deploy/Dockerfile.gateway').read_text()
assert '--with-http_auth_request_module' in gateway_docker
admin_js = (ROOT / 'admin_frontend/admin/app.js').read_text()
for key, label in MEMBER_ROLES.items():
    assert re.search(rf"{key}:'[^']+（{label}）'", admin_js), '身份中英文选项须与官网一致'
assert 'registry.npmjs.org/pdfjs-dist/' in gateway_docker
# 防止重新指定包内不存在的 cmaps 目录条目，导致 Alpine tar 解压失败。
gateway_commands = ' '.join(gateway_docker.replace('\\\n', ' ').split())
assert 'sha256sum -c - && tar -xzf reader.tgz &&' in gateway_commands, 'PDF.js 须校验后完整解压'
assert '/srv/admin/pdfjs/cmaps/*.bcmap' in gateway_docker, '构建时须检查 PDF.js 字符映射文件'
for path in ('/pdfjs/pdf.js', '/pdfjs/pdf.worker.js', '/pdfjs/cmaps/'):
    assert path in admin_js and '/srv/admin' + path in gateway_docker
# 合并镜像只复制三个前端及入口配置，不能带入 Python、初始化来源或证书。
gateway_sources = {source for line in gateway_docker.splitlines() if line.startswith('COPY ') for source in line.split()[1:-1]}
assert 'COPY personal_frontend/dist/ /srv/personal/' in gateway_docker
assert gateway_sources == {'personal_frontend/dist/', 'public_frontend/deliverables/logo/casino-symbol.svg', 'admin_frontend/admin', 'deploy/nginx.conf.template', 'deploy/acme-stream.conf', 'deploy/https-redirect.conf', 'deploy/gateway-entrypoint.sh'} | {
    'public_frontend/dist/' + name for name in ('lab.html', 'lab.js', 'api.js', 'lab.css', 'gold.css')}
for old_file in ('Dockerfile', 'nginx.conf', 'nginx-http.conf', 'nginx-https.conf'):
    assert not (ROOT / 'public_frontend' / old_file).exists(), '舊版部署入口不再維護'
for source in (ROOT / 'scripts').glob('*.py'):
    ast.parse(source.read_text(), filename=str(source))
assert 'lab.json' not in (ROOT / 'deploy/Dockerfile').read_text()

# 首次来源转换及升级测试可以识别旧格式。网页、当前示例和验收脚本只对接 SQLite11。
for path in ('public_frontend/dist/api.js', 'public_frontend/dist/lab.js', 'public_frontend/qa-lab.mjs',
             'public_frontend/contracts/models.ts', 'public_frontend/contracts/example.ts',
             'public_frontend/contracts/example.json', 'admin_frontend/admin/app.js'):
    text = (ROOT / path).read_text()
    assert not re.search(r'\b(?:memberships|isCurrent|authVersion|_version|portraitAssetId|pdfAssetId|publishState)\b', text), path
subprocess.run(['node', '--check', str(ROOT / 'admin_frontend/admin/app.js')], check=True)
for path in ('public_frontend/qa-lab.mjs', 'public_frontend/contracts/check.mjs'):
    subprocess.run(['node', '--check', str(ROOT / path)], check=True)
for source in (ROOT / 'public_frontend/dist').glob('*.js'):
    subprocess.run(['node', '--check', str(source)], check=True)
for source in (ROOT / 'deploy').glob('*.sh'):
    # Ubuntu 的 /bin/sh 是 dash，TLS 維護腳本明確使用 Bash 陣列及 pipefail。
    shell = 'bash' if source.read_text().startswith('#!/bin/bash\n') else 'sh'
    subprocess.run([shell, '-n', str(source)], check=True)
print('PASS: Python imports, public/admin contracts, 5-table dictionary, YAML boundaries, JS/shell syntax.')
print('Scope: basic checks only. Regression suite is a separate command; no HTTP listener, Docker or deployment here.')
