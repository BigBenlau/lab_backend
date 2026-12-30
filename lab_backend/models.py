"""SQLite 與 API 的明確契約；不讀取本機參考資料。"""
from datetime import date, datetime, timezone, timedelta
from typing import Annotated, Generic, Literal, TypeVar
from urllib.parse import unquote, urlsplit
import re
import unicodedata

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, Tag, field_validator, model_validator

Id = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,199}$")]
Short = Annotated[str, Field(max_length=500)]
Name = Annotated[str, Field(min_length=1, max_length=500)]
LoginName = Annotated[str, Field(min_length=3, max_length=80, pattern=r'^[a-z0-9][a-z0-9._-]{2,79}$')]
Password = Annotated[str, Field(min_length=1, max_length=128)]

def check_password(value):
    """只校验新密码，不改变已有账号的登录方式。空格不能代替符号。"""
    groups = (any(c.isupper() for c in value), any(c.islower() for c in value),
              any(c.isdecimal() for c in value), any(unicodedata.category(c)[0] in 'PS' for c in value))
    if sum(groups) < 3 or value.casefold() in {
            'password1', 'password123', 'password1!', 'passw0rd', 'password!', 'qwerty123',
            'abc12345', 'abc123456', '12345678a!', 'welcome1', 'admin123', 'admin1234', 'admin123!',
            'password123!', 'passw0rd!', 'qwerty123!', 'abc12345!', 'welcome123!', 'admin1234!'}:
        raise ValueError('请选择更安全的密码')
    return value


NewPassword = Annotated[str, Field(min_length=8, max_length=128,
    description='大小写字母、数字和符号四类中至少包含三类，不能为常见弱密码或账号名。'), AfterValidator(check_password)]
# 键是 SQLite 和管理接口的身份代码，值是公开 title。毕业年月只改变状态，不改变学位。
MEMBER_ROLES = {'professor': 'PROFESSOR', 'phd_student': 'PHD', 'masters_student': 'MSC',
                'undergraduate': 'BSC', 'postdoc': 'POSTDOC',
                'research_assistant': 'RESEARCH ASSISTANT', 'visiting_researcher': 'VISITING RESEARCHER'}
FUTURE_MONTH = '毕业／离组年月不能晚于当前月份'


def lab_now():
    """统一实验室月界，不受容器时区影响。"""
    return datetime.now(timezone(timedelta(hours=8)))


def lab_month():
    return lab_now().isoformat()[:7]


def check_month(value):
    """格式由 AlumniSince 校验，固定宽度的年月可以直接比较。"""
    if value > lab_month():
        raise ValueError(FUTURE_MONTH)
    return value


# 合照和毕业年月共用格式，只有毕业年月另受实验室当前月份限制。
YearMonth = Annotated[str, Field(min_length=7, max_length=7,
    pattern=r'^(?:[1-9][0-9]{3}|0[1-9][0-9]{2}|00[1-9][0-9]|000[1-9])-(?:0[1-9]|1[0-2])$')]
AlumniSince = Annotated[YearMonth, Field(
    description='毕业或离组年月为 YYYY-MM，不能晚于 UTC+8 当月，null 表示在组。'), AfterValidator(check_month)]
PDF_PATH_PATTERN = r'/assets/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.[pP][dD][fF]'
MemberRole = Literal[*MEMBER_ROLES]
Portrait = Annotated[str, Field(min_length=1, max_length=2048)]


def blank_as_null(value):
    """只把空白选填文字折叠为 null，保留非空原文。"""
    return None if isinstance(value, str) and not value.strip() else value


def now() -> str:
    """產生含 UTC 時區的時間字串，供內容與審計共用。"""
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def safe_url(value: str, *, relative: bool = True) -> str:
    """僅檢查字串，不抓取外部 URL；相對資產由公開前端提供。"""
    decoded = unquote(value)
    if len(value) > 2048 or any(ord(c) < 33 for c in decoded) or '\\' in decoded:
        raise ValueError('URL 含不允許字元')
    parsed = urlsplit(decoded)
    if parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username and not parsed.password:
        return value
    if relative and not parsed.scheme and not parsed.netloc and decoded.startswith(('./assets/', '/assets/')):
        if '..' not in parsed.path.split('/') and not decoded.startswith('//'):
            return value
    raise ValueError('URL 僅允許 http/https 或 ./assets/、/assets/ 路徑')


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_max_length=50000)

    @field_validator('*')
    @classmethod
    def check_common_values(cls, value, info):
        """在字段上验证，错误可以直接定位到照片、链接或来源网址。"""
        key = info.field_name
        if key in ('createdAt', 'updatedAt', 'at') and datetime.fromisoformat(value).tzinfo is None:
            raise ValueError(f'{key} 需要时区')
        if isinstance(value, str) and value:
            if key in ('url', 'portrait') or key.endswith('Url'):
                safe_url(value, relative=key in ('url', 'portrait'))
            if key == 'pdfPath' and not re.fullmatch(PDF_PATH_PATTERN, value):
                raise ValueError('pdfPath 须为 /assets/ 下的 PDF 路径')
            if key.endswith('Email') and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value):
                raise ValueError(f'{key} 格式不正确')
        return value


class Link(Model):
    label: Name
    url: Annotated[str, Field(min_length=1, max_length=2048)]


# 成功／錯誤包裝供所有入口共用；回應模型也會出現在離線 OpenAPI。
class ApiError(Model):
    detail: str
    fields: list[list[str | int]] | None = None


class AdminError(ApiError):
    code: str
    suggestion: str | None = None


class Ok(Model):
    ok: Literal[True]


Item = TypeVar('Item')


class Items(Model, Generic[Item]):
    items: list[Item]


class Author(Model):
    personId: Id | None = None
    name: Name


IMAGE_TYPES = ('image/svg+xml', 'image/png', 'image/jpeg', 'image/webp')


def normalize_stored_photo(row: dict) -> None:
    """仅读取旧库、回收站和备份时兼容完整日期。先验证真实日期，再在内存中保留年月。"""
    meta = row.get('metadata')
    value = meta.get('takenAt') if isinstance(meta, dict) else None
    if isinstance(value, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        date.fromisoformat(value)
        row['metadata'] = {**meta, 'takenAt': value[:7]}


PhotoMonth = Annotated[YearMonth, Field(description='合照拍摄年月为 YYYY-MM，未填写时为 null。')]


class AssetMetadata(Model):
    """首页合照可选填拍摄年月。文档或外部链接可另存显示名称和来源。"""
    mimeType: Literal[*IMAGE_TYPES, 'application/pdf'] = 'image/png'
    takenAt: PhotoMonth | None = None
    caption: str | None = None
    purpose: Literal['group_photo', 'other'] = 'other'

    _caption = field_validator('caption', mode='before')(blank_as_null)

    @model_validator(mode='after')
    def check_group_photo(self):
        """PDF 可作一般資產，但不能被當成首頁合照。"""
        if self.takenAt is not None and self.purpose != 'group_photo':
            raise ValueError('只有首页合照可以设置拍摄年月')
        if self.purpose == 'group_photo' and not self.mimeType.startswith('image/'):
            raise ValueError('合照必須是圖片類型')
        return self


class DocumentMetadata(AssetMetadata):
    """PDF 和普通外链需要独立的显示名称，照片不保存此字段。"""
    displayName: Short | None = None
    credit: Short | None = None

    _optional = field_validator('displayName','credit',mode='before')(blank_as_null)


class Asset(Model):
    id: Id
    url: Annotated[str, Field(min_length=1, max_length=2048)]
    metadata: Annotated[AssetMetadata, Tag('image')] | Annotated[DocumentMetadata, Tag('document')] = Field(default_factory=AssetMetadata)

    @model_validator(mode='after')
    def check_display_name(self):
        if isinstance(self.metadata, DocumentMetadata) and is_image(self.model_dump()):
            raise ValueError('图片只需填写说明')
        return self


def is_image(row):
    """外部普通链接归入其他，只有标为合照的外部链接按图片管理。"""
    return (row['metadata']['mimeType'].startswith('image/') and not row['url'].lower().endswith('.pdf')
            and (row['metadata']['purpose'] == 'group_photo' or not re.match('https?://', row['url'], re.I)))


def asset_name(row):
    """管理列表、回收站和操作记录共用一套名称，避免显示服务器路径。"""
    meta = row['metadata']
    if is_image(row):
        kind = '首页合照' if meta['purpose'] == 'group_photo' else '一般图片'
    else:
        kind = '外部链接' if row['url'].lower().startswith(('http:', 'https:')) else 'PDF'
    return (meta.get('displayName') or '').strip() or (meta.get('caption') or '').strip() or f"{kind} · {row['id']}"


class Person(Model):
    id: Id
    familyName: Name
    givenName: Name
    englishName: Short | None = Field(default=None, description='英文名，可留空；null 或空字串表示不顯示，不改變姓／名排序。')
    portrait: Portrait | None = None
    bioMarkdown: str | None = None
    interests: Annotated[list[Short], Field(max_length=100)] = []
    role: MemberRole = Field(description='唯一身份，旧 faculty 规范为 professor')
    alumniSince: AlumniSince | None = None
    publicEmail: Short | None = None
    links: Annotated[list[Link], Field(max_length=30)] = []

    _optional = field_validator('englishName','alumniSince','portrait','bioMarkdown','publicEmail',mode='before')(blank_as_null)

    @field_validator('role', mode='before')
    @classmethod
    def legacy_professor(cls, value):
        return 'professor' if value == 'faculty' else value

    @field_validator('familyName', mode='before')
    @classmethod
    def uppercase_family(cls, value):
        """先转大写再验证长度，统一表单、CSV 和升级工具的写入结果。"""
        return value.strip().upper() if isinstance(value, str) and value.strip() else value


class Publication(Model):
    id: Id
    sourceUrl: str | None = None
    title: Name
    authors: Annotated[list[Author], Field(min_length=1, max_length=100)]
    year: Annotated[int, Field(ge=1800, le=2200)]
    type: Literal['conference', 'journal', 'workshop'] = 'conference'
    venueName: str | None = None
    venueShortName: Short | None = None
    tags: list[Name] = []
    pdfPath: Annotated[str, Field(min_length=1, max_length=2048, pattern=f'^{PDF_PATH_PATTERN}$',
        description='官網同源 /assets/ 下的 PDF 路徑；null 表示無下載檔案。檔案由公開前端提供。')] | None = None

    _optional = field_validator('venueName','venueShortName','sourceUrl','pdfPath',mode='before')(blank_as_null)

    @field_validator('tags', mode='before')
    @classmethod
    def unique_tags(cls, values):
        """按首次出现顺序保留拼写，搜索与精确筛选不区分大小写。"""
        if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
            return values
        seen = {}
        for item in values:
            if text := item.strip():
                seen.setdefault(text.casefold(), text)
        return list(seen.values())


class ChangeStamp(Model):
    """時間與操作者是一個整體；每次變更以同一個 JSON 欄位寫入。"""
    at: str
    by: Name


class History(Model):
    """只屬於儲存／管理回應；不讓內容表單指定操作者或時間。"""
    created: ChangeStamp
    updated: ChangeStamp


class StoredAsset(Asset, History):
    """資產同樣使用合併的建立／更新紀錄。"""


class StoredPerson(Person, History):
    """成員的資料庫模型。"""


class StoredPublication(Publication, History):
    """論文的資料庫模型。"""


class PersonView(Person):
    """讀取才產生姓名及論文清單；不加入 SQLite 或可寫入模型。"""
    name: str = Field(json_schema_extra={'readOnly': True})
    publicationIds: list[Id] = Field(json_schema_extra={'readOnly': True})


def person_status(row):
    """只用毕业或离组年月判定状态。"""
    return 'alumni' if row['alumniSince'] is not None else 'member'


class PersonSummary(Model):
    """公开名片不包含原始身份、拆分姓名或简介。"""
    id: Id
    englishName: Short | None
    name: str = Field(json_schema_extra={'readOnly': True}, description='名字及大写姓氏，选填英文名单独返回。')
    title: Literal[*MEMBER_ROLES.values()] = Field(json_schema_extra={'readOnly': True},
        description='学生只返回学位缩写，官网根据 status 为在读学生加上 STUDENT。')
    portrait: Portrait | None
    status: Literal['member', 'alumni'] = Field(json_schema_extra={'readOnly': True}, description='只由 alumniSince 是否为 null 计算。')
    alumniSince: AlumniSince | None

    @model_validator(mode='after')
    def check_status(self):
        """公开列表和详情都必须按同一个年月计算状态。"""
        if self.status != person_status(vars(self)):
            raise ValueError('成员状态和毕业或离组年月不一致')
        return self


class PublicPerson(PersonSummary):
    """详情附加履历，关联论文由外层 publications 提供。"""
    bioMarkdown: str | None
    interests: list[Short]
    publicEmail: Short | None
    links: list[Link]


class PublicPublication(Model):
    """论文列表和个人页面使用相同的完整论文投影。"""
    class Author(Model):
        """公开署名始终带 personId，未关联时为 null。"""
        personId: Id | None
        name: Name

    id: Id
    title: Name
    year: Annotated[int, Field(ge=1800, le=2200)]
    type: Literal['conference', 'journal', 'workshop']
    venueName: str | None
    venueShortName: Short | None
    tags: list[Name]

    authors: Annotated[list[Author], Field(min_length=1, max_length=100)]
    pdfPath: Annotated[str, Field(min_length=1, max_length=2048, pattern=f'^{PDF_PATH_PATTERN}$')] | None
    sourceUrl: str | None


class PersonDetail(Model):
    """單人成員及其論文共用同一次 SQLite 讀取快照。"""
    person: PublicPerson
    publications: list[PublicPublication]


class GroupPhoto(Model):
    """公开合照不含非图片的显示名称字段。"""
    class AssetMetadata(Model):
        """未填写的说明和拍摄年月为 null。"""
        mimeType: Literal[*IMAGE_TYPES]
        takenAt: PhotoMonth | None
        caption: str | None
        purpose: Literal['group_photo']

    id: Id
    url: Annotated[str, Field(min_length=1, max_length=2048)]
    metadata: AssetMetadata


class Home(Model):
    """Home 和 News 共用合照，无须读取论文表。"""
    assets: list[GroupPhoto]


class User(Model):
    id: Id
    displayName: Name
    login: LoginName
    active: bool = True
    passwordHash: str
    version: Annotated[int, Field(ge=1)] = 1
    createdAt: str = Field(default_factory=now)

class Audit(Model):
    id: Id
    at: str
    actor: str
    action: Short
    target: Short = ''
    result: Literal['success', 'denied']


MODELS = {'assets': Asset, 'people': Person, 'publications': Publication}
ALL_MODELS = {'assets': StoredAsset, 'people': StoredPerson, 'publications': StoredPublication,
              'users': User, 'audit': Audit}
FILES = {key: f'{key}.csv' for key in ALL_MODELS}
META = {'version': 1}
# 30人／300篇是性能估算，沒有成員或論文筆數上限。
ROW_LIMITS = {'assets': 1000, 'users': 1000}


def blank_content_field(resource, data):
    """只检查新写入的必填文字。读取历史记录与恢复快照时保留原文。"""
    if resource == 'people':
        for field in ('familyName', 'givenName'):
            if not data[field].strip():
                return field
        if any(not link['label'].strip() for link in data['links']):
            return 'links'
    elif resource == 'publications':
        if not data['title'].strip():
            return 'title'
        if any(not author['name'].strip() for author in data['authors']):
            return 'authors'
    return None


def new_metadata(actor: str = 'system') -> dict:
    """API／CSV 新增共用一次時間取樣，避免兩個紀錄分別組裝而遺漏。"""
    stamp = ChangeStamp(at=now(), by=actor).model_dump()
    return {**META, 'created': stamp.copy(), 'updated': stamp.copy()}


def person_name(row: dict) -> str:
    """組合顯示姓名；不把格式化字串另存一份，也不以名字推斷身份。"""
    return f"{row['givenName']} {row['familyName']}"


def person_sort_key(row: dict):
    """姓→名→ID穩定排序；Unicode正規化及casefold，不猜測漢字拼音。"""
    return (*(unicodedata.normalize('NFKC', row[k]).casefold().strip()
              for k in ('familyName', 'givenName')), row['id'])


def publication_index(publications: list[dict]) -> dict[str, list[str]]:
    """一輪建立反向索引，只用本次交易資料；同文同人只加入一次；輸入為入庫順序，輸出由新到舊。"""
    index = {}
    for paper in reversed(publications):
        for person_id in dict.fromkeys(a['personId'] for a in paper['authors'] if a['personId']):
            index.setdefault(person_id, []).append(paper['id'])
    return index


def person_view(row: dict, index: dict) -> dict:
    """讀取模型的衍生欄位永不作為寫入來源。"""
    return {**public_row('people', row),
            'publicationIds': index.get(row['id'], [])}


def data_only(resource: str, row: dict) -> dict:
    """以模型欄位白名單移除私有管理欄位，供公開投影使用。"""
    return {key: row[key] for key in MODELS[resource].model_fields}


def empty_state() -> dict:
    """建立初始化／驗證／恢復使用的空資料集。"""
    return {key: [] for key in ALL_MODELS}


def validate_state(state: dict) -> None:
    """在提交鎖內執行：容量/唯一性/關聯不能只靠表單檢查。"""
    if set(state) != set(ALL_MODELS):
        raise ValueError('資料集合不完整')
    for resource, model in ALL_MODELS.items():
        fields = set(model.model_fields)
        ids = set()
        limit = ROW_LIMITS.get(resource)
        if limit is not None and len(state[resource]) > limit:
            raise ValueError(f'{resource} 超過安全容量，需先維護')
        for row in state[resource]:
            if resource in MODELS:
                if set(row) != fields | META.keys():
                    raise ValueError('管理欄位不完整')
                if type(row['version']) is not int or row['version'] < 1:
                    raise ValueError('版本無效')
                model.model_validate({k: row[k] for k in fields})
            else:
                model.model_validate(row)
            if 'id' in row:
                if row['id'] in ids:
                    raise ValueError(f'{resource} ID 重複')
                ids.add(row['id'])
    identities = [u['login'] for u in state['users']]
    if len(identities) != len(set(identities)):
        raise ValueError('登入身份重複')
    if state['users'] and not any(u['active'] for u in state['users']):
        raise ValueError('必須保留一位啟用的本地管理員')
    # 唯一可寫關聯是作者personId，直接驗證即可，不再維護通用關聯遍歷器。
    people_ids = {person['id'] for person in state['people']}
    for paper in state['publications']:
        for author in paper['authors']:
            ref = author['personId']
            if ref and ref not in people_ids:
                raise ValueError(f'publications 關聯 people/{ref} 不存在，不能刪除被引用資料')


def public_row(resource: str, row: dict) -> dict:
    """唯讀資料不附帶未使用的反查清單；頁面需要關聯時才建立索引。"""
    data = data_only(resource, row)
    if resource == 'people':
        data['name'] = person_name(row)
    return data
