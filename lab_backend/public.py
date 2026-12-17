"""四個頁面查詢入口；每次唯讀 SQLite，不提供整站輸出或單篇論文 API。"""
from fastapi import APIRouter, Request, HTTPException
from .models import MEMBER_ROLES, ApiError, Home, Id, PersonDetail, PersonSummary, PublicPerson, PublicPublication, person_sort_key, person_name, person_status, public_row


router = APIRouter(prefix='/api/v1/public', tags=['public'], responses={
    503: {'model': ApiError, 'description': 'SQLite 儲存忙碌或不可用；代理產生的 503 也可能不是 JSON。'},
})


def page_fields(model, row):
    """以回應模型作白名單；不把儲存欄位或其他頁面資料一併送出。"""
    return {key: row[key] for key in model.model_fields}


@router.get('/home', response_model=Home, summary='获取首页合照')
def home(request: Request):
    """只读取合照，沿用入库顺序。固定网站文字由前端维护。"""
    store = request.app.state.store
    with store.connection() as conn:
        photos = store.read_rows(conn, 'assets', suffix="WHERE json_extract(metadata, '$.purpose')='group_photo' ORDER BY rowid")
    return {'assets': [public_row('assets', a) for a in photos]}


def person_fields(model, row):
    """从唯一身份计算职衔及状态，照片只公开地址。"""
    return page_fields(model, {**row, 'name': person_name(row), 'status': person_status(row),
                               'title': MEMBER_ROLES[row['role']]})


@router.get('/people', response_model=list[PersonSummary], summary='取得全部成員簡介',
            description='包含成員及校友，按姓／名／ID排序；不含完整聯絡方式、興趣或論文資料，空資料回傳 []。')
def people(request: Request):
    """以明確欄位白名單產生名片；同時避免額外欄位進入嚴格回應模型。"""
    store = request.app.state.store
    with store.connection() as conn:
        rows = store.read_rows(conn, 'people', fields=('id', 'familyName', 'givenName', 'englishName',
                                                      'portrait', 'role', 'alumniSince'))
    return [person_fields(PersonSummary, row) for row in sorted(rows, key=person_sort_key)]


@router.get('/people/{person_id}', response_model=PersonDetail, summary='取得單人成員詳情及論文',
            description='person_id 僅匹配 ID；person 與 publications 來自同一 SQLite 快照，作者關聯按 authors[].personId 判定。',
            responses={404: {'model': ApiError, 'description': '成員不存在。'}})
def person_detail(person_id: Id, request: Request):
    """只維護論文端的作者關聯；成員詳情一次回傳反查結果。"""
    store = request.app.state.store
    with store.connection() as conn:
        people = store.read_rows(conn, 'people', suffix='WHERE id=?', parameters=(person_id,))
        if not people:
            raise HTTPException(404, '找不到成员')
        papers = store.read_rows(conn, 'publications', parameters=(person_id,), suffix="""
            WHERE EXISTS (SELECT 1 FROM json_each(authors) WHERE json_extract(value, '$.personId')=?)
            ORDER BY rowid DESC""")
    return {'person': person_fields(PublicPerson, people[0]),
            'publications': [page_fields(PublicPublication, p) for p in papers]}


@router.get('/publications', response_model=list[PublicPublication], summary='取得全部論文',
            description='按新增入庫順序倒序，保留 authors 署名順序。pdfPath 是同源 PDF 路徑或 null；無單篇論文接口。')
def publications(request: Request):
    """列表一次取得完整論文，前端保留新增倒序，篩選及呈現下載入口。"""
    return [page_fields(PublicPublication, row) for row in request.app.state.store.read(('publications',))['publications']]
