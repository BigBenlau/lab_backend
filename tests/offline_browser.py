"""可选本机 Chromium 回归。只读页面代码，拦截所有请求，完全离线且不启动监听。"""
from pathlib import Path
import json
import subprocess
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = 'https://campus.invalid/'
ADMIN = 'https://editor.invalid/'
WIDTHS = [320, 360, 375, 390, 414, 600, 601, 768, 900, 1024, 1440]
FILES = {'lab.html':'text/html', 'lab.js':'text/javascript', 'api.js':'text/javascript',
         'index.html':'text/html','app.js':'text/javascript','style.css':'text/css',
         'lab.css':'text/css','gold.css':'text/css'}
PAPERS = [dict(id=f'p{i}', title=f'Paper {i} · Example', year=2026, type='journal', tags=[],
               venueName='Journal of Examples', venueShortName='JE', authors=[dict(name='Test Author',personId='a')])
          for i in range(1,55)]
PEOPLE = [dict(id='a',name='Ming EXAMPLE',englishName=None,title='PHD',portrait=None,alumniSince=None,status='member'),
          dict(id='b',name='Emma SAMPLE',englishName=None,title='MSC',portrait='/assets/sample.svg',alumniSince='2025-01',status='alumni')]


def check(browser):
    context=browser.new_context(offline=True,service_workers='block',viewport={'width':1440,'height':860})
    page=context.new_page()
    page.set_default_timeout(5000)
    errors, requests=[], []
    page.on('pageerror',lambda exc: errors.append(str(exc)))
    people=[dict(p) for p in PEOPLE]
    papers=list(PAPERS)
    photos=[dict(id=key,url=f'/assets/{key}.svg',metadata=dict(purpose='group_photo',
                 mimeType='image/svg+xml',caption=None,takenAt=month))
            for key,month in [('first','2025-11'),('second',None)]]
    settings=dict(name='Test Lab',fullName='Testing',institution='Lab',links=[],introduction='Intro',
                  aboutMarkdown='About us',homeText={},pageText={'memberPapers':'Publications'})
    edits=[]
    old=False
    def serve(route):
        req=route.request
        url=urlsplit(req.url)
        path=url.path
        admin=url.hostname=='editor.invalid'
        if url.hostname not in ('editor.invalid','campus.invalid'):
            errors.append(url.hostname)
            return route.abort()
        filename=path[1:] or ('index.html' if admin else 'lab.html')
        if admin and path.startswith('/preview/'):
            # 与后台的预览白名单一致，拒绝预览误用官网指纹地址。
            name=path.removeprefix('/preview/')
            if name not in ('lab.html','lab.js','api.js','lab.css','gold.css'):
                errors.append(path)
                return route.abort()
            return route.fulfill(body=(ROOT/'public_frontend/dist'/name).read_bytes(),
                                 content_type=FILES[name]+'; charset=utf-8')
        if filename in FILES:
            directory='admin_frontend/admin' if admin else 'public_frontend/dist'
            source=f'{directory}/{filename}'
            data=subprocess.check_output(['git','show','HEAD:'+source],cwd=ROOT) if old else (ROOT/source).read_bytes()
            return route.fulfill(body=data,content_type=FILES[filename]+'; charset=utf-8')
        if path.endswith('.svg'):
            return route.fulfill(body='<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48"/>',
                                 content_type='image/svg+xml')
        def reply(data,status=200,headers=None):
            return route.fulfill(json=data, status=status, headers=headers or {})
        if admin and path=='/api/v1/admin/homepage':
            if req.method=='PUT':
                edits.append(json.loads(req.post_data))
                return reply(dict(ok=True))
            data=dict(name=settings['name'],aboutMarkdown=settings['aboutMarkdown'],
                      introduction=settings['introduction'],**settings['pageText'])
            site=dict(siteSettings=settings,assets=[],opportunities=[])
            return reply(dict(version='a'*64,data=data,preview=dict(site=site,photos={'assets':photos},
                              people=people,publications=papers)))
        if admin and (path=='/data/site.json' or path.startswith('/api/') and not path.startswith('/api/v1/')):
            errors.append(path)
            return route.abort()
        if path=='/data/site.json':
            return reply(dict(siteSettings=dict(name='Test Lab',fullName='Testing',institution='Lab'),assets=[],opportunities=[]))
        if path=='/api/home':
            return reply(dict(assets=photos))
        if path=='/api/people':
            return reply(people)
        if path.startswith('/api/people/'):
            person=next((p for p in people if p['id']==path.split('/')[-1]),None)
            return reply(dict(person=person,publications=[])) if person else reply({},404)
        if path=='/api/publications':
            time.sleep(.135)
            return reply(papers)
        if path=='/api/v1/auth/session':
            return reply(dict(user=dict(id='admin',active=True,version=1,displayName='Synthetic'),csrf='synthetic',expiresIn=234),
                         headers={'X-Session-Absolute-In':'2200'})
        if path=='/api/v1/admin/references':
            refs=[dict(id=f'a{i}',label='Example '+str(i),year=2026,version=1,
                       slots=[dict(index=0,proof=str(i)*64,name='Chon Kit Lao',ambiguous=False)]) for i in range(3)]
            return reply(dict(people=[],assets=[],publications=refs[1:] if requests else refs))
        if path=='/api/v1/admin/content/people':
            if req.method=='GET':
                return reply(dict(items=[]))
            requests.append(json.loads(req.post_data))
            if len(requests)==1:
                return reply(dict(code='paper_link_conflict',detail='Conflict',fields=[['paperLinks',0,'missing']]),409)
            return reply(dict(data=requests[-1]['data'],version=1),201)
        if path=='/api/v1/admin/content/assets':
            return reply(dict(items=[dict(version=1,data=photos[0],fileSize=None)]))
        return reply({},404)
    context.route('**/*',serve)
    def settle(selector):
        page.locator(selector).first.wait_for()
        page.wait_for_timeout(90)
    def fits(tag):
        width=page.evaluate('document.documentElement.scrollWidth - innerWidth')
        assert width<=0,(tag,width)
    # 无焦点、同样的合成数据。基线来自 Git 中的页面代码，不读初始站点数据。
    for name,selector in [('member','.person'),('publications','#paper-results h3')]:
        old=True
        page.goto(PUBLIC+'#'+name)
        page.reload()
        settle(selector)
        if name=='member':
            # 基线只替换本轮预期改变的文字，其他布局仍逐像素比较。
            page.locator('#current-members .news-type').evaluate("n=>n.textContent='PHD STUDENT'")
        baseline=page.screenshot()
        old=False
        page.reload()
        settle(selector)
        assert page.screenshot()==baseline, name+' desktop appearance changed'
    link=page.locator('a[href="#publications/p35"]')
    def open_paper():
        link.evaluate("n=>n.scrollIntoView({block:'center',behavior:'instant'})")
        y=link.bounding_box()['y']
        link.click()
        settle('.breadcrumb')
        return y
    def position(y):
        settle('#paper-results h3')
        assert abs(link.bounding_box()['y']-y)<2,(link.bounding_box()['y'],y)
        assert link.evaluate('a=>document.activeElement===a')
    y=open_paper()
    papers.insert(0,dict(PAPERS[0],id='new'))
    page.go_back()
    position(y)
    page.go_forward()
    settle('.breadcrumb')
    papers.pop(0)
    page.locator('.breadcrumb').click()
    position(y)
    open_paper()
    papers.remove(PAPERS[34])
    page.go_back()
    settle('#paper-results h3')
    assert page.evaluate('scrollY')>1000
    people[0].update(name='Alex '+'X'*85,title='VISITING RESEARCHER')
    # 保留长姓名和非学生对照，同时覆盖三种学位。第二位原本就是 MSC 校友。
    for title in ('BSC','MSC','PHD'):
        people.append(dict(PEOPLE[0],id=title,name=title+' EXAMPLE',title=title))
        if title!='MSC':
            people.append(dict(PEOPLE[1],id=title+'-alum',name=title+' SAMPLE',title=title))
    page.goto(PUBLIC+'#member')
    settle('.person')
    expected=['VISITING RESEARCHER','BSC STUDENT','MSC STUDENT','PHD STUDENT','MSC','BSC','PHD']
    for width in WIDTHS:
        page.set_viewport_size(dict(width=width,height=800))
        fits(width)
        assert page.locator('.person .news-type').all_text_contents()==expected,width
        assert page.locator('.person').evaluate_all('rows=>rows.every(r=>r.scrollWidth<=r.clientWidth+1)'),width
    # 整卡由姓名链接覆盖，直接点击照片中心坐标，检查命中的确是同一链接。
    avatar=page.locator('.person .avatar').first.bounding_box()
    page.mouse.click(avatar['x']+avatar['width']/2, avatar['y']+avatar['height']/2)
    settle('.profile-layout')
    assert not page.locator('.profile-layout aside').count()
    page.go_back()
    settle('.person')
    page.locator('.person h3 a').first.focus()
    page.keyboard.press('Enter')
    settle('.profile-layout')
    for width in WIDTHS:
        page.set_viewport_size(dict(width=width,height=800))
        fits('detail '+str(width))
    page.set_viewport_size(dict(width=320,height=800))
    for key,label in [('BSC','BSC STUDENT'),('MSC','MSC STUDENT'),('PHD','PHD STUDENT'),
                      ('BSC-alum','BSC'),('b','MSC'),('PHD-alum','PHD')]:
        page.goto(PUBLIC+'#member/'+key)
        settle('.profile-layout')
        assert page.locator('.page-heading h1 + p').inner_text()==label,key
        fits('student '+key)
    # 用真实轮播按钮检查有年月和无年月的切换，窄屏和桌面都要显示完整。
    page.goto(PUBLIC+'#home')
    settle('.gallery-date')
    for width in (320,1440):
        page.set_viewport_size(dict(width=width,height=800))
        stamp=page.locator('.gallery-date')
        assert stamp.inner_text()=='2025.11'
        assert stamp.evaluate('n=>n.getBoundingClientRect().left>=0 && n.getBoundingClientRect().right<=innerWidth')
        page.locator('.gallery-next').click()
        assert stamp.inner_text()=='YYYY.MM'
        page.locator('.gallery-prev').click()
        assert stamp.inner_text()=='2025.11'
    people[0]=PEOPLE[0].copy()
    page.goto(ADMIN+'#/people')
    page.get_by_role('button',name='新增成员').click()
    page.locator('[name=familyName]').fill('Lao')
    page.locator('[name=givenName]').fill('Chon Kit')
    page.locator('[name=englishName]').fill('Ben')
    page.locator('[name=role]').select_option('professor')
    settle('[name=paperLink]')
    assert page.locator('#expiry').is_visible()
    assert page.locator('[name=paperLink]:checked').count()==3
    page.locator('[name=paperLink]').last.uncheck()
    for width in WIDTHS:
        page.set_viewport_size(dict(width=width,height=800))
        fits('admin '+str(width))
    page.get_by_role('button',name='保存成员并关联 2 篇').click()
    settle('[name=excludedPaper]')
    assert page.locator('[name=givenName]').input_value()=='Chon Kit'
    assert page.locator('[name=paperLink]:checked').count()==1
    page.get_by_role('button',name='保存成员并关联 1 篇').click()
    settle('#notice')
    assert [len(r['paperLinks']) for r in requests]==[2,1]
    # 同一会话里切到页面文字，双击编辑后跨页预览。成员关联来自预览，不能写进文字草稿。
    page.get_by_role('link',name='页面文字').click()
    frame=page.frame_locator('iframe.site-preview')
    assert frame.locator('.gallery-date').inner_text()=='2025.11'
    frame.locator('[data-copy="aboutMarkdown"]').dblclick()
    frame.locator('textarea.copy-editor').fill('Updated **introduction**')
    page.get_by_role('button',name='成员',exact=True).click()
    frame.locator('.person').first.wait_for()
    assert frame.locator('.person .news-type').all_text_contents()==['PHD STUDENT',*expected[1:]]
    frame.locator('.person h3 a').first.click()
    frame.locator('.member-papers .paper').first.wait_for()
    assert frame.locator('.page-heading h1 + p').inner_text()=='PHD STUDENT'
    assert not frame.locator('.profile-layout aside').count()
    frame.locator('[data-copy="memberPapers"]').dblclick()
    frame.locator('input.copy-editor').fill('New heading')
    frame.locator('input.copy-editor').press('Enter')
    page.get_by_role('button',name='论文',exact=True).click()
    frame.locator('#paper-results h3 a').first.click()
    frame.locator('[data-copy="allPapers"]').wait_for()
    assert page.url==ADMIN+'#/homepage'
    page.get_by_role('button',name='首页',exact=True).click()
    assert frame.locator('.about-text strong').inner_text()=='introduction'
    page.get_by_role('button',name='保存并公开').click()
    page.get_by_text('网站文字已保存并公开',exact=True).wait_for()
    assert edits==[dict(version='a'*64,data=dict(name='Test Lab',introduction='Intro',
                   aboutMarkdown='Updated **introduction**',memberPapers='New heading'))]
    page.get_by_role('link',name='资产管理').click()
    page.get_by_role('button',name='编辑',exact=True).click()
    month=page.locator('[name=takenAt]')
    assert month.get_attribute('type')=='month' and month.input_value()=='2025-11'
    month.fill('2024-02')
    assert month.input_value()=='2024-02'
    month.fill('')
    assert month.input_value()==''
    assert not errors,errors
    context.close()
    print('PASS offline Chromium, desktop comparisons, slow history, responsive widths, keyboard, member conflict, text preview, photo month')


if __name__=='__main__':
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True, args=['--disable-background-networking'])
        try:
            check(browser)
        finally:
            browser.close()
