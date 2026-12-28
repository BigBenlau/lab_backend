"""Demo 帳密登入與帳戶管理；public 匿名唯讀，所有登入帳戶都是 admin。"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import math
import secrets
import threading
import time
import uuid
from datetime import datetime
from typing import Literal

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field

from .models import Audit, Id, Items, LoginName, Model, Name, NewPassword, Ok, Password, Short, User, now

PASSWORDS = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
SESSION_SECONDS = 8 * 60 * 60
IDLE_SECONDS = 30 * 60


def deny(detail='没有操作权限', status=403, *, code=None, **info):
    """統一中止 API 操作；錯誤訊息不得附上密碼或 Cookie。"""
    raise HTTPException(status, dict(detail=detail, code=code, **info) if code else detail)


def audit(state, actor, action, target='', result='success'):
    """内容移除及恢复可附短名称，和业务同事务提交。禁止记录请求正文或凭据。"""
    state['audit'].append({'id': uuid.uuid4().hex, 'at': now(), 'actor': actor,
                           'action': action, 'target': target, 'result': result})


def verify_password(encoded, value):
    """用 Argon2 比對密碼；損壞的雜湊同樣視為驗證失敗。"""
    try:
        return PASSWORDS.verify(encoded, value)
    except (VerificationError, InvalidHashError):
        return False


def strong_password(value):
    """CLI 與 API 共用新密碼規則；登入舊密碼不套用這個長度下限。"""
    from pydantic import TypeAdapter
    return TypeAdapter(NewPassword).validate_python(value)


@dataclass(slots=True, repr=False)
class Session:
    """tokenHash 是 sessions 的字典键。所有时间都使用同一单调时钟。"""
    user_id: str
    csrf: str
    issued_at: float
    last_active_at: float
    expires_at: float
    version: int

    def remaining(self, stamp):
        return min(self.expires_at, self.last_active_at + IDLE_SECONDS) - stamp

    def absolute_remaining(self):
        """只向页面提供绝对期限剩余秒数，不能用业务请求延长它。"""
        return max(0, math.ceil(self.expires_at - time.monotonic()))


class Security:
    """單一程序的基本 Cookie Session；重啟即登出，不快取業務內容。"""
    def __init__(self, config):
        """保存設定與記憶體 Session，不再讀取 MFA 金鑰。"""
        self.config = config
        self.cookie = config.session_cookie
        self.sessions: dict[str, Session] = {}
        self.failures = {}
        self.lock = threading.RLock()
        # 只串行化账号提交和会话替换，不在持有 sessions 锁时等待 SQLite。
        self.account_lock = threading.Lock()
        self.password_slots = threading.BoundedSemaphore(2)
        # 查无此账号时也执行一次 Argon2 验证，减少通过响应耗时猜测账号的机会。
        self.dummy_hash = PASSWORDS.hash(secrets.token_urlsafe(32))

    def login_limit(self, login, *, failed=False):
        """进程内按账号限制十分钟内连续失败次数，配合网关的来源限流。"""
        stamp = time.monotonic()
        key = self.digest(login)
        with self.lock:
            self.failures = {k: v for k, v in self.failures.items() if v[1] > stamp}
            # 窗口从第一次失败开始，后续失败沿用原截止时间，避免不断延长锁定。
            count, until = self.failures.get(key, (0, stamp + 600))
            if count >= 6:
                raise HTTPException(429, {'detail': '登录尝试过多，请稍后再试', 'code': 'login_limited'},
                                    headers={'Retry-After': str(math.ceil(until - stamp))})
            if failed:
                if len(self.failures) >= 4096 and key not in self.failures:
                    self.failures.pop(next(iter(self.failures)))
                self.failures[key] = (count + 1, until)

    @contextmanager
    def password_work(self):
        """避免同時執行過多 Argon2；昂貴運算不持有 SQLite 寫鎖。"""
        if not self.password_slots.acquire(blocking=False):
            deny('密码验证忙碌，请稍后重试', 429)
        try:
            yield
        finally:
            self.password_slots.release()

    @staticmethod
    def digest(token):
        """Session 索引只保存 Cookie 的雜湊。"""
        return hashlib.sha256(token.encode()).hexdigest()

    def _prune(self, stamp):
        """任一时限到达即失效，边界不提供宽限。"""
        self.sessions = {k: s for k, s in self.sessions.items() if s.remaining(stamp) > 0}

    def issue(self, user):
        """成功验证后才替换同账号的旧登录，其他账号不受影响。"""
        if 'role' in user:
            deny()  # 登录只允许已验证的新版账号结构，拒绝意外的旧权限字段。
        if not user['active']:
            deny('请重新登录', 401)
        token, csrf = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        with self.lock:
            stamp = time.monotonic()
            self._prune(stamp)
            session = Session(user['id'], csrf, stamp, stamp, stamp + SESSION_SECONDS, user['version'])
            self.revoke(user['id'])
            self.sessions[self.digest(token)] = session
        return token, session

    def lifetime(self, session, *, activity=False):
        """后台检查只读倒计时。成功的业务请求可以延长闲置期限，不能延长绝对期限。"""
        with self.lock:
            stamp = time.monotonic()
            if session.remaining(stamp) <= 0:
                return 0
            if activity:
                session.last_active_at = stamp
            return math.ceil(session.remaining(stamp))

    def actor(self, request, state):
        """每次讀最新帳戶；停用或改密碼後，舊 Session 不可繼續寫入。"""
        with self.lock:
            self._prune(time.monotonic())
            session = self.sessions.get(self.digest(request.cookies.get(self.cookie, '')))
            user = next((u for u in state['users'] if session and u['id'] == session.user_id), None)
            if not user or not user['active'] or user['version'] != session.version:
                deny('请重新登录', 401)
            if 'role' in user:
                deny()
            if request.method not in ('GET', 'HEAD', 'OPTIONS'):
                supplied = request.headers.get('x-csrf-token', '')
                if not supplied.isascii() or not secrets.compare_digest(supplied, session.csrf):
                    deny('登录凭据已失效，请重新登录', code='csrf_invalid')
            return user, session

    def preflight(self, request, store):
        """匿名請求在解析 body 及讀資料庫前拒絕；寫交易仍要重查 actor。"""
        with self.lock:
            self._prune(time.monotonic())
            if self.digest(request.cookies.get(self.cookie, '')) not in self.sessions:
                deny('请重新登录', 401)
        return self.actor(request, store.read(('users',)))

    def revoke(self, user_id):
        """帳戶變更時撤銷該帳戶的所有登入。"""
        with self.lock:
            self.sessions = {k: s for k, s in self.sessions.items() if s.user_id != user_id}

    def logout(self, request):
        """只移除這次瀏覽器登入的 Session。"""
        with self.lock:
            if self.sessions.pop(self.digest(request.cookies.get(self.cookie, '')), None) is None:
                deny('请重新登录', 401)


class Credentials(Model):
    login: LoginName
    password: Password


class NewLocalUser(Credentials):
    displayName: Name
    password: NewPassword


class ChangePassword(Model):
    currentPassword: Password
    newPassword: NewPassword


class Access(Model):
    active: bool
    version: int = Field(ge=1)


class UserInfo(Model):
    """回應白名單獨立於儲存模型，新增私有欄位不會自動洩漏給瀏覽器。"""
    id: Id
    displayName: Name
    login: LoginName
    active: bool
    version: int = Field(ge=1, json_schema_extra={'readOnly': True}, description='账号修改后递增，不能作为登录凭据。')
    createdAt: str = Field(json_schema_extra={'readOnly': True})


class Identity(Model):
    user: UserInfo
    csrf: str
    expiresIn: int = Field(ge=0, le=IDLE_SECONDS, description='闲置 30 分钟或登录满 8 小时即失效。查询会话不会延期。')


class PasswordChanged(Ok):
    signInRequired: Literal[True]


class AuditPage(Items[Audit]):
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    warnings: list[str]


def public_user(user):
    """管理畫面可讀帳戶資料，不包含密碼雜湊或 Session 內部資料。"""
    return {key: user[key] for key in UserInfo.model_fields}


def same_credentials(current, checked):
    """驗密碼後確認帳戶沒有被停用或並行修改憑證。"""
    return bool(current and checked and current['active']
                and current['version'] == checked['version'] and current['passwordHash'] == checked['passwordHash'])


def build_user(body: NewLocalUser):
    """網頁及 CLI 共用帳戶組裝；呼叫時不得持有 SQLite 寫交易。"""
    if body.login.casefold() == body.password.casefold():
        deny('密码不能与账号相同', 422, code='password_matches_login', fields=[['password']])
    if not body.displayName.strip():
        deny('请输入显示名称', 422, code='name_required', fields=[['displayName']])
    return User(id=uuid.uuid4().hex, displayName=body.displayName.strip(), login=body.login,
                passwordHash=PASSWORDS.hash(body.password)).model_dump()


router = APIRouter(prefix='/api/v1/auth', tags=['auth'])
admin_router = APIRouter(prefix='/api/v1/admin', tags=['users'])


@router.post('/login', response_model=Identity)
def login(body: Credentials, request: Request, response: Response):
    """只驗帳號密碼；資料庫再次確認憑證後才建立 Cookie Session。"""
    store, sec = request.app.state.store, request.app.state.security
    sec.login_limit(body.login)
    checked = next((u for u in store.read(('users',))['users'] if u['login'] == body.login), None)
    with sec.password_work():
        valid = verify_password(checked['passwordHash'] if checked else sec.dummy_hash, body.password)
    if not valid or not checked or not checked['active']:
        sec.login_limit(body.login, failed=True)
        deny('账号或密码错误', 401, code='invalid_credentials')
    def operation(state):
        """登入審計與最新帳戶檢查在同一交易中完成。"""
        user = next((u for u in state['users'] if u['id'] == checked['id']), None)
        if not same_credentials(user, checked):
            deny('账号或密码错误', 401, code='invalid_credentials')
        audit(state, user['id'], 'auth.login')
        return user
    with sec.account_lock:
        user = store.change(operation, resources=('users',))
        token, session = sec.issue(user)
        with sec.lock:
            sec.failures.pop(sec.digest(body.login), None)
    response.set_cookie(sec.cookie, token, secure=sec.config.secure_cookie, httponly=True,
                        samesite='strict', path='/', max_age=SESSION_SECONDS)
    response.headers['X-Session-Absolute-In'] = str(session.absolute_remaining())
    return {'user': public_user(user), 'csrf': session.csrf, 'expiresIn': sec.lifetime(session)}


@router.get('/session', response_model=Identity)
def session(request: Request):
    """重新整理管理頁時恢復登入狀態。"""
    user, session = request.app.state.security.actor(request, request.app.state.store.read(('users',)))
    return {'user': public_user(user), 'csrf': session.csrf,
            'expiresIn': request.app.state.security.lifetime(session)}


@router.post('/logout', response_model=Ok)
def logout(request: Request, response: Response):
    """撤銷目前登入並移除 Cookie。"""
    sec = request.app.state.security
    sec.logout(request)
    response.delete_cookie(sec.cookie, path='/', secure=sec.config.secure_cookie, httponly=True, samesite='strict')
    return {'ok': True}


@router.post('/password', response_model=PasswordChanged)
def password(body: ChangePassword, request: Request):
    """驗證目前密碼後更新，無需 TOTP 或額外近期驗證步驟。"""
    store, sec = request.app.state.store, request.app.state.security
    checked, _ = sec.actor(request, store.read(('users',)))
    with sec.password_work():
        if not verify_password(checked['passwordHash'], body.currentPassword):
            deny('当前密码不正确', 400, code='wrong_password', fields=[['currentPassword']])
        if checked['login'].casefold() == body.newPassword.casefold():
            deny('密码不能与账号相同', 422, code='password_matches_login', fields=[['newPassword']])
        encoded = PASSWORDS.hash(body.newPassword)
    def operation(state):
        """更新密碼與帳戶版本，讓其他已開啟頁面的舊 Session 失效。"""
        user, _ = sec.actor(request, state)
        if not same_credentials(user, checked):
            deny('账号已变更，请重新登录', 409)
        user.update(passwordHash=encoded, version=user['version'] + 1)
        audit(state, user['id'], 'auth.password')
        return user['id']
    with sec.account_lock:
        sec.revoke(store.change(operation, resources=('users',)))
    return {'ok': True, 'signInRequired': True}


@admin_router.get('/users', response_model=Items[UserInfo])
def list_users(request: Request):
    """取得帳戶列表；身份檢查與資料讀取使用同一份快照。"""
    state = request.app.state.store.read(('users',))
    request.app.state.security.actor(request, state)
    return {'items': [public_user(user) for user in state['users']]}


@admin_router.post('/users', status_code=201, response_model=UserInfo)
def create_user(body: NewLocalUser, request: Request):
    """登入管理員直接新增帳密帳戶；不再有待註冊狀態或金鑰設定。"""
    store, sec = request.app.state.store, request.app.state.security
    sec.actor(request, store.read(('users',)))
    with sec.password_work():
        user = build_user(body)
    def operation(state):
        """鎖內重查權限及唯一名稱，帳戶與審計一起提交。"""
        actor, _ = sec.actor(request, state)
        if any(u['login'] == user['login'] for u in state['users']):
            deny('账号已存在，请更换账号', 409, code='login_taken', fields=[['login']])
        state['users'].append(user)
        audit(state, actor['id'], 'user.created', user['id'])
        return public_user(user)
    return store.change(operation, resources=('users',))


@admin_router.patch('/users/{user_id}', response_model=UserInfo)
def update_user(user_id: Id, body: Access, request: Request):
    """只改啟用狀態，不接受自訂 role；最後一名管理員不可停用。"""
    def operation(state):
        """以版本避免覆寫其他管理員的操作。"""
        actor, _ = request.app.state.security.actor(request, state)
        user = next((u for u in state['users'] if u['id'] == user_id), None)
        if user is None:
            deny('找不到账号', 404)
        if body.version != user['version']:
            deny('账号已被修改，请刷新后再试', 409)
        if user['active'] == body.active:
            return public_user(user)
        if not body.active and sum(u['active'] for u in state['users']) == 1:
            deny('必须保留至少一位启用的管理员', 422, code='last_admin')
        user.update(active=body.active, version=user['version'] + 1)
        audit(state, actor['id'], 'user.access_changed', user_id)
        return public_user(user)
    with request.app.state.security.account_lock:
        result = request.app.state.store.change(operation, resources=('users',))
        # 重复提交相同状态不改变版本，不撤销现有会话。
        if result['version'] != body.version:
            request.app.state.security.revoke(user_id)
    return result


@admin_router.get('/audit', response_model=AuditPage)
def list_audit(request: Request, offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=200),
               actor: Short | None = None, action: Short | None = None,
               start: datetime | None = None, end: datetime | None = None):
    """分頁查看核心內容操作紀錄。"""
    request.app.state.security.actor(request, request.app.state.store.read(('users',)))
    if any(t is not None and t.tzinfo is None for t in (start, end)) or (start and end and end <= start):
        deny('请选择有效的日期范围', 422)
    return request.app.state.store.read_audit(offset, limit, actor, action, start, end)
