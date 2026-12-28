"""两套入口共用的边界。先授权，再解析正文，上传只开放给内容写接口。"""
import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import json
import logging
import re
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.datastructures import UploadFile
from starlette.requests import ClientDisconnect
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Config
from .models import ApiError, AdminError, FUTURE_MONTH, lab_now
from .store import Store, StoreError, MAX_REQUEST, json_loads

MIB = 1024 * 1024
CODES = {400: 'invalid_request', 401: 'session_invalid', 403: 'forbidden', 404: 'not_found',
         405: 'method_invalid', 409: 'conflict', 413: 'too_large', 415: 'unsupported_type',
         422: 'invalid_fields', 429: 'busy', 503: 'unavailable'}


def problem(status, detail, admin=True, **extra):
    """只传递受控错误信息，公开接口沿用原有结构。"""
    info = detail if isinstance(detail, dict) else {'detail': detail}
    if admin:
        info.setdefault('code', CODES.get(status, 'unexpected'))
    return JSONResponse({**info, **extra}, status_code=status)


async def upload_form(scope, receive):
    """流式限额同时覆盖分块传输。一个请求只允许一个文件，文件句柄由边界关闭。"""
    size = 0
    async def limited():
        nonlocal size
        message = await receive()
        # 整个请求还包含表单边界和业务 JSON，单个文件的 10 MiB 限额在解析后单独检查。
        size += len(message.get('body', b''))
        if size > 11 * MIB:
            raise HTTPException(413, '上传请求超过 11 MiB')
        return message

    async with Request(scope, limited).form(max_files=1, max_fields=3, max_part_size=MAX_REQUEST) as form:
        # 普通字典访问会隐藏重复字段。拒绝同名的 payload、文件或改名指令，避免歧义。
        if (len(form.multi_items()) != len(form) or set(form) - {'payload', 'file', 'restoreId', 'pdfName', 'confirmDuplicate'}
                or not isinstance(form.get('payload'), str)
                or any(not isinstance(form[k], str) for k in form if k != 'file')
                or 'file' in form and 'restoreId' in form):
            raise HTTPException(422, '请检查上传项目，上传新文件与选用已有文件不能同时进行')
        data = json_loads(form['payload'])
        if not isinstance(data, dict) or not isinstance(data.get('data'), dict):
            raise HTTPException(422, '表单信息不完整')
        media = {}
        if 'file' in form:
            file = form['file']
            if not isinstance(file, UploadFile) or not file.size or not file.filename:
                raise HTTPException(422, '请选择非空文件')
            if file.size > 10 * MIB:
                raise HTTPException(413, '每个文件不能超过 10 MiB')
            media.update(suffix=Path(file.filename).suffix.lower(), raw=await file.read())
        for key in ('pdfName', 'restoreId'):
            if key in form:
                if not form[key] or len(form[key]) > 200:
                    raise HTTPException(422, '文件名称或恢复信息不正确')
                media[key] = form[key]
        if not media:
            raise HTTPException(422, '缺少文件或改名信息')
        resource = scope['path'].split('/')[5]
        # 确认仅作用于本次论文 PDF 上传，不能用于普通修改、改名、恢复或其他资源。
        if 'confirmDuplicate' in form:
            if resource != 'publications' or 'raw' not in media or form['confirmDuplicate'] != 'true':
                raise HTTPException(422, '重复上传确认只适用于重新提交的论文 PDF')
            media['confirmDuplicate'] = True
        if resource == 'assets' and ('raw' in media or 'restoreId' in media):
            # 上传新资产的实际 URL 由事务分配；浏览器无需提供储存路径。
            data['data'].setdefault('url', '/assets/pending')
        # 文件只在本次请求中传递，业务部分交回原有 JSON 路由，复用同一套模型和版本校验。
        scope['state']['media'] = media
        return json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()


class Boundary:
    """预检在读取请求体之前执行，数据库写锁内还要重查最新账号。"""
    def __init__(self, app, config, admin=False):
        self.app, self.config, self.admin = app, config, admin
        self.uploading = False

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope['headers'])
        supplied = headers.get(b'x-request-id', b'')
        request_id = supplied.decode() if re.fullmatch(b'[a-f0-9]{32}', supplied) else uuid.uuid4().hex
        scope.setdefault('state', {})['request_id'] = request_id

        session = None

        async def secured(message):
            """错误和成功响应统一禁止缓存。日志不包含请求内容、账号或文件名。"""
            if message['type'] == 'http.response.start':
                if self.admin and message['status'] >= 400:
                    logging.getLogger('lab').warning('admin_error status=%s request_id=%s', message['status'], request_id)
                additions = [(b'cache-control', b'no-store'), (b'x-content-type-options', b'nosniff'),
                             (b'referrer-policy', b'no-referrer'), (b'x-frame-options', b'DENY'),
                             (b'x-request-id', request_id.encode()),
                             (b'content-security-policy', b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
                if self.admin:
                    additions.append((b'x-lab-time', str(int(lab_now().timestamp()*1000)).encode()))
                # 成功业务请求同步剩余秒数，后台轮询不算活动，不传输其他 Session 数据。
                if session and 200 <= message['status'] < 300:
                    if path.startswith('/api/v1/admin/'):
                        seconds = app.security.lifetime(session, activity=True)
                        additions.append((b'x-session-expires-in', str(seconds).encode()))
                    if path.startswith('/api/v1/admin/') or path == '/api/v1/auth/session':
                        additions.append((b'x-session-absolute-in', str(session.absolute_remaining()).encode()))
                message['headers'] = [(k, v) for k, v in message.get('headers', []) if k.lower() not in {a[0] for a in additions}] + additions
            await send(message)

        async def reject(status, detail):
            await problem(status, detail, self.admin)(scope, receive, secured)

        method, path = scope['method'], scope['path']
        if self.admin and method not in ('GET', 'HEAD', 'OPTIONS'):
            if not self.config.accepts_origin(headers.get(b'origin', b'').decode('latin1'),
                                              headers.get(b'host', b'').decode('latin1')):
                return await reject(403, {'detail': '页面来源不匹配，请从管理入口重新打开', 'code': 'origin_invalid'})
        if self.admin and path.startswith('/api/') and (path, method) != ('/api/v1/auth/login', 'POST'):
            app = scope['app'].state
            try:
                _, session = await run_in_threadpool(app.security.preflight, Request(scope), app.store)
            except HTTPException as exc:
                return await reject(exc.status_code, exc.detail)
            except (StoreError, ValueError, OSError):
                return await reject(503, '暂时无法验证账号，请稍后重试')

        mime = headers.get(b'content-type', b'').split(b';')[0].strip().lower()
        multipart = self.admin and mime == b'multipart/form-data'
        if multipart:
            if method not in ('POST', 'PUT') or not re.fullmatch(r'/api/v1/admin/content/(people|assets|publications)(/[\w-]+)?', path):
                return await reject(415, '此操作不支持上传文件')
            # 仅适用于单 worker 的同一事件循环。检查和占用之间不能 await，退出时由 finally 释放。
            if self.uploading:
                return await reject(429, '另一个文件正在处理，请稍后重试')
            self.uploading = True
        try:
            if multipart:
                try:
                    body = await upload_form(scope, receive)
                except ClientDisconnect:
                    return
                except StarletteHTTPException as exc:
                    if exc.status_code == 400 and str(exc.detail).startswith('Part exceeded maximum size'):
                        return await reject(413, '表单文字超过 256 KiB')
                    detail = exc.detail if exc.status_code in (413, 422) else '上传表单不完整或含多个文件'
                    return await reject(exc.status_code, detail)
                except (ValueError, RecursionError):
                    return await reject(400, '上传表单格式错误')
                except OSError:
                    return await reject(503, '无法暂存文件，请联系管理员检查磁盘')
                if len(body) > MAX_REQUEST:
                    return await reject(413, '表单文字超过 256 KiB')
                scope['headers'] = [(k, v) for k, v in scope['headers'] if k not in (b'content-type', b'content-length')]
                scope['headers'] += [(b'content-type', b'application/json'), (b'content-length', str(len(body)).encode())]
            else:
                body = bytearray()
                while True:
                    message = await receive()
                    if message['type'] == 'http.disconnect':
                        return
                    body.extend(message.get('body', b''))
                    if len(body) > MAX_REQUEST:
                        return await reject(413, '请求内容超过 256 KiB')
                    if not message.get('more_body', False):
                        break
                body = bytes(body)
                if self.admin and body:
                    if mime != b'application/json':
                        return await reject(415, '不支持此请求格式')
                    try:
                        json_loads(body.decode('utf-8'))
                    except (ValueError, RecursionError):
                        return await reject(400, '请求格式错误或含重复字段')
            sent = False
            async def replay():
                """FastAPI 统一按原有 JSON 模型校验数据。"""
                nonlocal sent
                if not sent:
                    sent = True
                    return {'type': 'http.request', 'body': body, 'more_body': False}
                return await receive()
            await self.app(scope, replay, secured)
        finally:
            if multipart:
                self.uploading = False


def create_app(admin=False):
    """建立指定入口的路由；此步驟不開 socket，也不初始化資料。"""
    config = Config.load()
    store = Store(config.storage, public=not admin)

    @asynccontextmanager
    async def lifespan(app):
        """服務期間持有管理鎖；先確認 SQLite 可讀，再接受帳密登入。"""
        if admin:
            from .auth import Security
            with store.maintenance(recovering=True):
                # 文件恢复依赖已提交的审计记录，先让 SQLite 完成中断事务的恢复。
                store.recover_journals()
                app.state.security = Security(config)
                store.read(('users',))
                from .content import maintain_media
                await run_in_threadpool(maintain_media, store)
                async def daily():
                    """同一个管理进程维护回收站，无额外 cron。"""
                    while True:
                        await asyncio.sleep(86400)
                        try:
                            await run_in_threadpool(maintain_media, store)
                        except (OSError, StoreError, ValueError):
                            logging.getLogger('lab').error('media_cleanup_failed')
                task = asyncio.create_task(daily())
                try:
                    yield
                finally:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
        else:
            store.read()
            yield

    errors = {404: '資料或路徑不存在', 405: '不支援此方法', 413: '請求超過 256 KiB',
              422: '欄位型別、範圍或關聯無效', 503: '儲存或服務暫不可用'}
    if admin:
        errors = {400: '请求无效', 401: '登录失效或账号密码错误', 403: '来源、凭据或权限验证失败',
                  404: '内容或文件不存在', 405: '此操作不可用', 409: '修改冲突、文件名或账号重复',
                  413: '正文、文件或请求超过限制', 415: '不支持的格式', 422: '字段、关联或文件无效',
                  429: '请求过于频繁或转换忙碌', 503: '存储或服务暂不可用'}
    app = FastAPI(title='Lab Admin API' if admin else 'Lab Public API', version='9.1.0' if admin else '8.0.0',
                  description='SQLite11 管理契约，19 个操作模板，Cookie 账号密码登录。' if admin else 'SQLite11 公开契约，4 个 GET，匿名只读，保存即公开，仅供 Docker 内网。',
                  servers=[{'url': '/', 'description': '管理頁同源 gateway'}] if admin else [{'url': 'http://lab-public-api:8000', 'description': 'Docker lab-content 內網；瀏覽器不可直連'}],
                  responses={code: {'model': AdminError if admin else ApiError, 'description': detail} for code, detail in errors.items()},
                  docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.store, app.state.config = store, config

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        """統一 HTTP 錯誤格式，不把請求內容寫入錯誤回應。"""
        detail = {404: '找不到所选内容', 405: '此操作不可用'}.get(exc.status_code, exc.detail) if admin else exc.detail
        response = problem(exc.status_code, detail, admin)
        if exc.status_code == 429 and exc.headers and 'Retry-After' in exc.headers:
            response.headers['Retry-After'] = exc.headers['Retry-After']
        return response

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValidationError)
    async def validation_error(request: Request, exc):
        # Pydantic errors() 可能包含原始 password/token，不可直接回傳或記錄。
        """只回傳錯誤欄位位置，避免 Pydantic 原始輸入洩漏秘密。"""
        resource = request.path_params.get('resource')
        body = getattr(exc, 'body', None)
        data = body.get('data') if isinstance(body, dict) else None
        if (resource == 'people' and request.method == 'PUT' and isinstance(data, dict)
                and data.keys() == {'removePortraitId'}):
            resource = 'removePortrait'
        fields = []
        for error in exc.errors():
            loc = list(error['loc'])
            # 联合类型的 Tag 不是表单字段。只保留当前资源，不能回显未知字段名或验证器名称。
            if resource and len(loc) > 2 and loc[:2] == ['body', 'data']:
                if loc.pop(2) != resource:
                    continue
            if error['type'] == 'extra_forbidden':
                loc = loc[:-1]
            if 'metadata' in loc:
                branch = loc.index('metadata') + 1
                if len(loc) > branch and loc[branch] in ('image', 'document'):
                    loc.pop(branch)
            if loc and loc[-1] == 'alumniSince' and FUTURE_MONTH in error['msg']:
                return problem(422, FUTURE_MONTH, admin, fields=[loc])
            if len(fields) < 20 and loc not in fields:
                fields.append(loc)
        password_error = any(path and path[-1] in ('newPassword', 'password') for path in fields)
        message = ('请输入 8–128 位密码，大小写字母、数字和符号至少包含三类，并避免常见弱密码'
                   if password_error and not request.url.path.endswith('/login') else '请检查必填项、格式和长度')
        return problem(422, message, admin, fields=fields)

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc):
        """回報業務規則錯誤；呼叫端的訊息不得包含敏感輸入。"""
        return problem(422, '内容格式、容量或关联不符合要求，请检查后重试', admin)

    @app.exception_handler(OSError)
    @app.exception_handler(StoreError)
    async def unavailable(request: Request, exc):
        """隱藏檔案路徑與儲存例外細節，提醒重新讀取確認結果。"""
        return problem(503, '存储暂不可用，请联系管理员并刷新确认操作结果', admin)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc):
        """未知例外只記類型，不將 traceback 或原始資料回傳。"""
        logging.getLogger('lab').error('request_failed type=%s request_id=%s', type(exc).__name__, request.state.request_id)
        response = problem(503, '服务暂时不可用', admin)
        response.headers.update({'X-Request-ID': request.state.request_id, 'Cache-Control': 'no-store'})
        return response

    @app.get('/healthz', include_in_schema=False)
    def health():
        """只表示程序仍可回應；內容故障不能被誤當成程序退出。"""
        return {'ok': True}

    @app.get('/readyz', include_in_schema=False)
    def ready():
        """驗證所有可服務內容；只供容器／監測使用，不由gateway代理。"""
        store.read()
        return {'ok': True}

    if admin:
        from . import auth, content
        for router in (auth.router, auth.admin_router, content.router):
            app.include_router(router)
        if config.dev:
            # 只保留本機開發邊界；Docker入口允許任意實際IP／域名。
            app.add_middleware(TrustedHostMiddleware, allowed_hosts=['127.0.0.1', 'localhost'])
            root = Path(__file__).resolve().parent.parent
            # 本地与网关一样只提供官网程序文件，排除首次导入目录。
            async def preview_file(request: Request):
                name = request.path_params['name']
                if name not in {'lab.html', 'lab.js', 'api.js', 'lab.css', 'gold.css'}:
                    raise HTTPException(404)
                return FileResponse(root / 'public_frontend/dist' / name)

            async def admin_symbol(request: Request):
                return FileResponse(root / 'public_frontend/deliverables/logo/casino-symbol.svg')

            app.add_route('/preview/{name}', preview_file)
            app.add_route('/casino-symbol.svg', admin_symbol)
            app.mount('/', StaticFiles(directory=root / 'admin_frontend/admin', html=True))
    else:
        from .public import router
        app.include_router(router)
    app.add_middleware(Boundary, config=config, admin=admin)
    if admin:
        # 驗證已由 Boundary 統一執行；在同一處描述 OpenAPI 的 Cookie／Header，
        # 避免只寫在文件，或為每個 handler 重複建立一套驗證 dependency。
        spec = app.openapi()
        spec['components']['securitySchemes'] = {'CookieSession': {
            'type': 'apiKey', 'in': 'cookie',
            'name': config.session_cookie}}
        for path, operations in spec['paths'].items():
            for method, operation in operations.items():
                login = path == '/api/v1/auth/login' and method == 'post'
                operation['security'] = [] if login else [{'CookieSession': []}]
                if login:
                    operation['responses']['429']['headers'] = {'Retry-After': {
                        'description': '达到账号登录失败上限时返回，表示建议等待的秒数',
                        'schema': {'type': 'integer', 'minimum': 1, 'maximum': 600}}}
                if '/content/' in path and method in ('post', 'put'):
                    success = operation['responses']['201' if method == 'post' else '200']
                    success['headers'] = {'X-File-Size': {
                        'description': '本地文件保存后的字节数，无可读文件时省略',
                        'schema': {'type': 'integer', 'minimum': 0}}}
                    operation['requestBody']['content']['multipart/form-data'] = {'schema': {
                        'type': 'object', 'required': ['payload'], 'additionalProperties': False,
                        'anyOf': [{'required': [key]} for key in ('file', 'restoreId', 'pdfName')],
                        'not': {'required': ['file', 'restoreId']},
                        'dependentRequired': {'confirmDuplicate': ['file']},
                        'properties': {
                            'payload': {'type': 'string', 'description': '原业务 JSON 字符串，上传资产时可省略 url'},
                            'file': {'type': 'string', 'format': 'binary', 'description': '单个文件 ≤10 MiB，与 restoreId 互斥'},
                            'restoreId': {'type': 'string', 'pattern': '^[a-f0-9]{32}$',
                                'description': '成员仅可选本人历史照片 ID。论文和资产使用对应的回收站文件 ID。'},
                            'pdfName': {'type': 'string', 'description': '论文文件名；省略时上传自动命名，单独传入可改名'},
                            'confirmDuplicate': {'type': 'string', 'const': 'true',
                                'description': '仅限论文上传。收到 409 pdf_duplicate 后由管理员确认，重新提交文件时携带。'}
                        }}}
                for status, response in operation['responses'].items():
                    if not status.startswith('2'):
                        continue
                    headers = response.setdefault('headers', {})
                    headers['X-Lab-Time'] = {'description':'服务器 Unix 毫秒，用于校准 UTC+8 月份上限',
                                              'schema':{'type':'integer'}}
                    if login or path == '/api/v1/auth/session' or path.startswith('/api/v1/admin/'):
                        headers['X-Session-Absolute-In'] = {
                            'description':'距离 8 小时绝对上限的秒数，继续登录也不会重置',
                            'schema':{'type':'integer','minimum':0,'maximum':28800}}
                    if path.startswith('/api/v1/admin/'):
                        headers['X-Session-Expires-In'] = {
                            'description':'成功操作后的会话剩余秒数，取闲置期限及绝对期限中的较短者',
                            'schema':{'type':'integer','minimum':0,'maximum':1800}}
                if method not in ('get', 'head', 'options'):
                    names = ['Origin'] if login else ['Origin', 'X-CSRF-Token']
                    operation.setdefault('parameters', []).extend({
                        'name': name, 'in': 'header', 'required': True,
                        'schema': {'type': 'string'},
                        'description': '与实际 Host（含端口）同源，正式用 https，HTTP 测试用 http' if name == 'Origin' else '取自登录或 session 响应的 csrf',
                    } for name in names)
    return app


def public_app():
    """Uvicorn 公開內容入口；僅掛載唯讀查詢路由。"""
    return create_app(admin=False)


def admin_app():
    """Uvicorn 管理入口；只由 HTTPS gateway 提供同源存取。"""
    return create_app(admin=True)
