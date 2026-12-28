"""Real offscreen Chromium behavior tests using the already installed PySide6."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --no-sandbox")
import test_support  # Redirect every library path before application imports.
import json
import threading
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from PySide6.QtCore import QEventLoop, QTimer, QUrl, QPoint, QPointF, QEvent, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PIL import Image
from src import paths
from src.db import Database
from src.importer import generate_thumbnail, compute_phash, import_files
from src.web import ai_api
from src.web.server import LibraryService, LocalServer

APP = QApplication.instance() or QApplication([])


def harbour_scene(n):
    from PIL import ImageDraw
    im = Image.new('RGB',(720,440),('#8dcddd','#8dcddd','#edb985')[n])
    draw = ImageDraw.Draw(im)
    draw.ellipse((475,53,587,165),fill='#fff3b5')
    draw.polygon([(0,221),(118,143),(230,201),(388,93),(550,220),(720,154),(720,295),(0,295)],fill='#498597')
    draw.rectangle((0,255,720,440),fill='#1a697e')
    for x,y in [(420,300),(506,350),(57,334),(107,382),(285,409)]:
        draw.rounded_rectangle((x,y,x+100,y+4),2,fill='#72b8c1')
    x=165+55*n
    draw.polygon([(x,290),(x+180,290),(x+150,322),(x+21,322)],fill='#ba563b')
    draw.polygon([(x+95,263),(x+95,89),(x+18,263)],fill='#fff6de')
    draw.polygon([(x+107,139),(x+107,263),(x+170,263)],fill='#ffd07c')
    draw.line((x+100,80,x+100,290),fill='#232f40',width=5)
    return im


class Page(QWebEnginePage):
    def __init__(self, profile):
        super().__init__(profile)
        self.errors = []

    def javaScriptConfirm(self, url, message):
        return False

    def javaScriptConsoleMessage(self, level, message, line, source):
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            self.errors.append(f"{source}:{line}: {message}")


class WebUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.icon_patch=patch('src.web.editor_service.fetch_icon',return_value=(None,None))
        cls.icon_patch.start()
        cls.db = Database()
        cls.category = cls.db.get_or_create_category("Many tags")
        cls.tags = [cls.db.get_or_create_tag(f"Tag {i:03}", cls.category) for i in range(145)]
        cls.members = []
        for index in range(65):
            source = paths.MEDIA_DIR / f"page-{index}.png"
            Image.new("RGB", (80, 120), (index * 3, 60, 90)).save(source)
            mid = cls.db.insert_media(source.name, paths.to_rel(source), source.name, "image", source.stat().st_size, 80, 120)
            generate_thumbnail(source, "image", mid)
            cls.members.append(mid)
        cls.gid = cls.db.create_group("Reader group", cls.members)
        single_path = paths.MEDIA_DIR / "single.png"
        Image.new("RGB", (80, 120), "#789abc").save(single_path)
        cls.single = cls.db.insert_media("single.png", "media/single.png", "Search fixture.png", "image", single_path.stat().st_size, 80, 120)
        generate_thumbnail(single_path, "image", cls.single)
        # Initialize numerical imports before the same-process browser event loop.
        # API tests exercise the real cold import; UI tests focus on edit/save behavior.
        compute_phash(single_path)
        cls.author = cls.db.get_or_create_author("Creator")
        cls.db.get_or_create_author("Empty creator")
        cls.db.add_authors_to_medias([cls.gid, cls.single], [cls.author])
        for index in range(3):
            source = paths.MEDIA_DIR / f"extra-{index}.png"
            Image.new("RGB", (80, 120), (60, index * 60, 90)).save(source)
            mid = cls.db.insert_media(source.name, paths.to_rel(source), source.name, "image", source.stat().st_size, 80, 120)
            generate_thumbnail(source, "image", mid)
            cls.db.add_authors_to_medias([mid], [cls.author])
        cls.service = LibraryService(cls.db)
        cls.server = LocalServer(("127.0.0.1", 0), cls.service)
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval":.02})
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.service.close()
        cls.db.close()
        cls.icon_patch.stop()

    def setUp(self):
        self.profile = getattr(self, 'shared_profile', None) or QWebEngineProfile()
        self.page = Page(self.profile)
        self.view = QWebEngineView()
        self.view.setPage(self.page)
        self.view.resize(1280, 800)
        self.view.show()
        self.page.setUrl(QUrl(self.url))
        self.wait_js("document.querySelectorAll('.media-card').length===5")

    def tearDown(self):
        errors = self.page.errors[:]
        self.view.close()
        self.view.deleteLater()
        self.page.deleteLater()
        QTest.qWait(50)
        if not hasattr(self, 'shared_profile'):
            self.profile.deleteLater()
        QTest.qWait(50)
        self.assertFalse(errors, errors)

    def js(self, source):
        result = []
        loop = QEventLoop()
        def received(value):
            result.append(value)
            loop.quit()
        self.page.runJavaScript(f"(()=>{{try{{return JSON.stringify({{value:(()=>{{{source}}})()}})}}catch(error){{return JSON.stringify({{error:String(error)}})}}}})()", received)
        QTimer.singleShot(6000, loop.quit)
        loop.exec()
        self.assertTrue(result, "JavaScript callback timed out")
        payload = json.loads(result[0] or "{}")
        self.assertNotIn("error", payload, payload)
        return payload.get("value")

    @contextmanager
    def second_page(self, *, shared=True):
        other = WebUI()
        if shared:
            other.shared_profile = self.profile
        other.setUp()
        try:
            yield other
        finally:
            other.tearDown()

    def submit_field(self, field, value, *, conflict=False):
        self.js(f"const n=document.querySelector('[data-field={field}]');n.value={json.dumps(value)};"
                "n.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#editor-save').click()")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click()")
        if conflict:
            self.wait_js("document.querySelector('#modal-error').textContent.includes('其他页面')")
        else:
            self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('#modal').open")

    def test_editor_clears_visible_title_in_library_and_detail(self):
        self.addCleanup(self.db.restore_annotations, self.db.annotation_snapshot([self.single]))
        self.db.save_editor([dict(id=self.single, alias="春日习作")])
        self.open_editor()
        self.js("""
            for(const field of ['alias','original_name']){
                const input=document.querySelector('[data-field='+field+']')
                input.value=''
                input.dispatchEvent(new Event('input',{bubbles:true}))
            }
            document.querySelector('#editor-save').click()
        """)
        self.wait_js("document.querySelector('#modal').open && document.querySelectorAll('.edit-diff tbody tr').length===2")
        self.assertEqual(self.js("return [...document.querySelectorAll('.edit-diff tbody tr td:last-child')].map(n=>n.textContent)"), ["（空）"] * 2)
        self.layout_guide_shot('emptyTitle-1', '#modal')
        self.js("document.querySelector('#modal-submit').click()")
        card = f'.media-card[data-id="{self.single}"]'
        self.wait_js(f"""document.body.dataset.page==='library' && !document.querySelector('#modal').open &&
            document.querySelector('{card} .card-name')?.textContent===''""")
        self.js(f"""document.querySelector('{card}').scrollIntoView({{block:'center'}})""")
        self.layout_guide_shot('emptyTitle-2', card)
        self.assertTrue(self.js(f"""return document.querySelector('{card} .card-preview').getAttribute('aria-label').includes('{self.single}')"""))
        self.js(f"""document.querySelector('{card} .card-preview').click()""")
        self.wait_js("document.querySelector('#detail').open && document.querySelector('.detail-body h2')?.textContent===''")
        self.js("document.querySelector('[data-action=edit-detail]').click()")
        self.wait_js("document.querySelector('[data-field=original_name]')?.value===''")
        self.assertEqual(self.js("return document.querySelector('[data-field=alias]').value"), '')
        self.js("location.hash='#manage'")
        self.wait_js("!!document.querySelector('[data-tag-action=ai-media]')")
        self.js("document.querySelector('[data-tag-action=ai-media]').click()")
        choice = f'#ai-matches [data-mid="{self.single}"]'
        self.wait_js(f"""document.querySelector('{choice} img')?.naturalWidth>0""")
        self.assertEqual(self.js(f"""return document.querySelector('{choice}').textContent"""), '')

    def test_untitled_group_in_roam_and_reader(self):
        self.addCleanup(self.db.restore_annotations, self.db.annotation_snapshot([self.gid]))
        self.js(f"location.hash='#edit?ids={self.gid}'")
        self.wait_js("document.querySelector('[data-field=original_name]')?.value==='Reader group' && !document.querySelector('#editor-save').disabled")
        self.submit_field('original_name', '')
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'time'}))")
        card = f"""document.querySelector('.rv-dates [data-rstar="{self.gid}"]')?.closest('.rv-card')"""
        self.wait_js(f"{card}?.querySelector('strong')?.textContent===''")
        self.js(f"{card}.querySelector('.rv-work').click()")
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]') && document.querySelector('.roam-reader-name').textContent===''")
        self.assertEqual(self.db.group_folder_name(self.gid), 'Reader group')

    def test_receipt_time_sort_detail_and_phone(self):
        from urllib.parse import urlencode
        tag = self.db.save_web_tag("帆船日记")
        self.addCleanup(self.db.delete_tag, tag)
        ids = []
        for index, (caption, stamp) in enumerate([
                ("港湾落日", "2025-08-03T18:21:03.042"),
                ("出海", "2025-08-03T07:52:41.527"),
                ("启航", "2025-08-02")]):
            path = paths.MEDIA_DIR / (caption + ".png")
            harbour_scene(2 - index).save(path)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, "image",
                                       path.stat().st_size, 720, 440, imported_at=stamp)
            ids.append(mid)
            self.addCleanup(self.db.delete_media, mid)
            generate_thumbnail(path, "image", mid)
            self.db.add_tags_to_medias([mid], [tag])
        self.db.save_editor([dict(id=ids[0], published_at="2025-07-29T10:20:00Z", description="傍晚的海面，最后一艘帆船正在回港。")])
        address = '#library?' + urlencode(dict(spec=json.dumps({"tag_ids":[tag]})))
        # A pending resize closes the desktop sort menu. Wait for the new layout before clicking.
        self.js("window.addEventListener('resize', () => requestAnimationFrame(() => window.receiptLayoutReady=true), {once:true})")
        self.view.resize(1170, 492)
        self.wait_js("window.receiptLayoutReady && innerWidth===1170")
        self.js("location.hash=" + json.dumps(address))
        self.wait_js("document.querySelectorAll('.card-preview img').length===3 && [...document.querySelectorAll('.card-preview img')].every(n=>n.naturalWidth)")
        self.assertEqual(self.js("return [...document.querySelectorAll('.media-card')].map(n=>+n.dataset.id)"), ids)
        self.pointer_click('#sort + .select-control .select-trigger')
        self.wait_js("document.querySelector('.select-popup')?.textContent.includes('最早接收')")
        self.layout_guide_shot('receiptTime-1', '.workspace', resize=False)
        self.pointer_click('.select-popup .select-option:nth-child(2)')
        self.wait_js(f"+document.querySelector('.media-card').dataset.id==={ids[-1]}")
        self.view.resize(1280, 800)
        self.pointer_click('.media-card .card-preview')
        stamp = "document.querySelector('.detail-meta [data-guide-topic=receiptTime]')?.closest('dt').nextElementSibling.textContent"
        self.wait_js(stamp + "==='2025-08-02'")
        self.pointer_click('[data-action=detail-close]')
        self.wait_js("!document.querySelector('#detail').open")
        self.pointer_click(f'.media-card[data-id="{ids[0]}"] .card-preview')
        self.wait_js(stamp + "==='2025-08-03 18:21:03'")
        self.wait_js("document.querySelector('#detail .detail-preview img')?.naturalWidth===720")
        self.js("document.querySelector('.detail-meta').scrollIntoView({block:'center'})")
        self.wait_js("document.querySelector('#detail').getAnimations().length===0")
        self.layout_guide_shot('receiptTime-2', '#detail')
        self.pointer_click('.detail-meta [data-guide-topic=receiptTime]')
        self.wait_js("document.querySelector('#feature-help a')?.hash==='#receiptTime'")

        self.profile.setHttpUserAgent(self.profile.httpUserAgent() + ' MediaFilesManagerAndroid/1')
        self.view.resize(375, 780)
        self.page.setUrl(QUrl(self.url + f'?phone=receipt#library?item={ids[0]}'))
        self.wait_js("document.querySelector('#phone-nav') && " + stamp + "==='2025-08-03 18:21:03'")
        self.js("document.querySelector('.detail-meta').scrollIntoView({block:'center'})")
        self.pointer_click('.detail-meta [data-guide-topic=receiptTime]')
        self.wait_js("document.querySelector('#feature-help a')?.hash==='#receiptTime'")
        self.assertTrue(self.js("""return ['.detail-meta','#feature-help'].every(s=>{
            const r=document.querySelector(s).getBoundingClientRect();return r.left>=0 && r.right<=innerWidth})"""))

    def test_detail_reveals_current_file_and_preserves_draft(self):
        from PIL import ImageDraw
        target = paths.MEDIA_DIR / '海角灯塔, 夕阳.png'
        frame = Image.new('RGB', (240, 150), '#94bfcd')
        draw = ImageDraw.Draw(frame)
        draw.rectangle((0, 110, 240, 150), fill='#4f777a')
        draw.rectangle((100, 45, 130, 115), fill='#ead9b5')
        draw.polygon([(93, 45), (115, 21), (137, 45)], fill='#a74d44')
        frame.save(target)
        mid = self.db.insert_media(target.name, paths.to_rel(target), target.name, 'image',
                                   target.stat().st_size, 240, 150, imported_at='2099-05-06')
        self.addCleanup(self.db.delete_media, mid)
        self.js("location.hash='#library?spec='+encodeURIComponent(JSON.stringify({keyword:'海角灯塔'}))")
        card = f'.media-card[data-id="{mid}"] .card-preview'
        self.wait_js(f"document.querySelector({json.dumps(card)})")
        self.pointer_click(card)
        control = '#detail .detail-actions [data-action=reveal-file]'
        self.wait_js(f"document.querySelector({json.dumps(control)})?.textContent==='打开所在文件夹'")
        self.wait_js("document.querySelector('#detail .detail-preview img')?.naturalWidth===240")
        positions = self.js("""return [...document.querySelector('.detail-main-actions').children]
            .map(node=>node.getBoundingClientRect().top)""")
        self.assertLess(max(positions) - min(positions), 2, positions)
        self.layout_guide_shot('revealFile-1', '#detail')
        self.js(f"""const field=document.querySelector('#detail-notes');
            field.value='还在编辑';field.dispatchEvent(new Event('input',{{bubbles:true}}));
            const button=document.querySelector({json.dumps(control)});
            window.revealCompleted=false;
            new MutationObserver(()=>{{if(!button.disabled)window.revealCompleted=true;}})
                .observe(button,{{attributeFilter:['disabled']}});""")
        with patch('src.web.server.reveal_file') as reveal:
            self.pointer_click(control)
            self.wait_js("window.revealCompleted")
            reveal.assert_called_once_with(target.resolve())
        self.assertTrue(self.js("""return document.querySelector('#detail').open &&
            document.querySelector('#detail-notes').value==='还在编辑' && !document.querySelector('#action-confirm')"""))

    def layout_guide_shot(self,name,selector=None,*,resize=True):
        directory=os.environ.get('MFM_LAYOUT_GUIDE_DIR')
        if not directory:return
        # A resize forces a new compositor frame but would dismiss open menus.
        if resize:
            width,height=self.view.width(),self.view.height()
            self.view.resize(width+1,height)
            QTest.qWait(180)
            self.view.resize(width,height)
        QTest.qWait(250)
        shot=self.view.grab()
        if selector:
            rect=self.js(f"const r=document.querySelector({json.dumps(selector)}).getBoundingClientRect();return [r.x,r.y,r.width,r.height].map(Math.round)")
            shot=shot.copy(*rect)
        self.assertTrue(shot.save(os.path.join(directory,name+'.webp'),'WEBP',95))

    def test_phone_choices_survive_keyboard_and_composition(self):
        from src.web.server import Handler
        original = Handler.dispatch
        def dispatch(handler, write):
            if handler.path == "/phone/progress":
                handler.rfile.read(int(handler.headers["Content-Length"]))
                return handler.json({"text":""})
            return original(handler,write)
        progress = patch.object(Handler,'dispatch',dispatch)
        progress.start()
        self.addCleanup(progress.stop)
        self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
        self.view.resize(360,740)
        self.page.setUrl(QUrl(self.url+'?phone=choices#library'))
        self.wait_js("document.querySelector('#phone-nav') && document.querySelectorAll('.media-card').length===5")
        tag = self.db.get_or_create_tag('海湾帆影', self.category)
        self.addCleanup(self.db.delete_tag, tag)
        self.js("document.querySelector('#refresh').click()")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tag}\"]') && !document.querySelector('#media-grid[aria-busy]')")
        self.pointer_click('#filters-toggle')
        self.wait_js("document.querySelector('#filter-tags + span button')?.offsetHeight")
        QTest.qWait(180)  # Let the filter panel finish its opening animation.
        self.pointer_click('#filter-tags + span button')
        self.wait_js("document.querySelector('dialog.select-popup[open] input')")
        self.assertFalse(self.js("return document.activeElement.matches('input')"))
        self.pointer_click('.select-popup input')
        self.wait_js("document.activeElement.matches('.select-popup input')")
        self.js("""window.searchField=document.activeElement;
            searchField.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}));
            searchField.value='hai';searchField.dispatchEvent(new InputEvent('input',{bubbles:true}));""")
        self.view.resize(360,305)
        self.wait_js("innerHeight===305 && document.querySelector('.select-popup')?.getBoundingClientRect().top>=0")
        self.assertTrue(self.js("""const key=new KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true});
            searchField.dispatchEvent(key);
            return document.activeElement===searchField && searchField.value==='hai' && !key.defaultPrevented &&
                document.querySelectorAll('.select-popup [role=option]').length>1;"""))
        self.js("""searchField.value='海湾';searchField.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true}));""")
        self.wait_js("document.querySelectorAll('.select-popup [role=option]').length===1")
        self.js("searchField.value='HWfy';searchField.dispatchEvent(new Event('input'))")
        self.wait_js("document.querySelectorAll('.select-popup [role=option]').length===1 && "
                     "document.querySelector('.select-popup [role=option]').textContent.includes('海湾帆影')")
        self.pointer_click('.select-popup [role=option]')
        self.wait_js("document.querySelector('.select-popup [aria-selected=true]')")
        self.view.resize(360,740)
        self.wait_js("innerHeight===740 && document.activeElement===searchField && searchField.value==='HWfy'")
        self.js("searchField.value='';searchField.dispatchEvent(new Event('input'))")
        self.pointer_click('.select-popup [role=option]')
        self.wait_js("document.querySelector('.choices-apply').textContent.includes('2')")
        self.assertFalse(self.js("return location.hash.includes('tag_ids')"))
        self.layout_guide_shot('phoneChoices-1')
        self.pointer_click('.choices-apply')
        self.wait_js("location.hash.includes('tag_ids') && document.querySelector('#filter-tags').selectedOptions.length===2")
        # Wait for the new route to finish, including the interval before it marks the grid busy.
        self.wait_js("document.querySelector('#result-count').textContent==='共 0 项' && !document.querySelector('#media-grid[aria-busy]')")
        self.js("document.querySelector('#filter-tags + span button').click()")
        self.wait_js("document.querySelector('.select-popup [role=option]')?.getAttribute('aria-selected')==='true'")
        self.pointer_click('.select-popup [role=option]')
        self.wait_js("document.querySelector('.choices-apply')?.textContent.includes('1')")
        self.assertTrue(self.js("return window.phoneCloseChoices()"))
        self.assertEqual(self.js("return document.querySelector('#filter-tags').selectedOptions.length"),2)
        self.js("document.querySelector('[data-route=manage]').click()")
        self.wait_js("document.querySelector('[data-tag-action=new-tag]')")
        self.view.resize(320,640)
        self.wait_js("innerWidth===320 && document.querySelector('[data-edit-tag]')")
        self.js("document.querySelector('[data-edit-tag]').scrollIntoView({block:'center'})")
        self.pointer_click('[data-edit-tag]')
        self.wait_js("document.querySelector('#inline-tag-category')?.offsetWidth>190")
        self.view.resize(320,300)
        self.wait_js("innerHeight===300")
        self.js("document.querySelector('#inline-tag-category').scrollIntoView({block:'center'})")
        self.pointer_click('#inline-tag-category')
        self.wait_js("document.querySelector('.category-popup [role=option]')")
        self.wait_js("document.querySelector('#toast').hidden")
        self.layout_guide_shot('phoneChoices-2')
        self.pointer_click('.category-popup [role=option]')
        self.wait_js("document.querySelector('#inline-tag-category').value==='Many tags' && !document.querySelector('.category-popup')")
        self.js("document.querySelector('[data-tag-action=inline-cancel]').click()")
        self.answer_dialog()
        self.wait_js("!document.querySelector('#inline-tag-name')")
        self.view.resize(360,740)
        self.wait_js("innerHeight===740")
        self.js("document.querySelector('[data-tag-action=new-tag]').click()")
        self.wait_js("document.querySelector('#manage-category')")
        QTest.qWait(180)
        self.pointer_click('#manage-category')
        self.wait_js("document.querySelector('#modal .category-popup')")
        self.view.resize(320,335)
        self.wait_js("innerWidth===320 && innerHeight===335 && document.activeElement.id==='manage-category'")
        QTest.keyClicks(self.view.focusProxy(),'Many')
        self.wait_js("document.querySelector('.category-popup .focused')?.textContent==='Many tags'")
        self.pointer_click('.category-popup .focused')
        self.wait_js("!document.querySelector('.category-popup') && document.querySelector('#manage-category').value==='Many tags'")
        self.assertTrue(self.js("return document.querySelector('#modal').open && document.documentElement.scrollWidth<=innerWidth"))

    def test_phone_tools_and_touch(self):
        """Exercise the APK layout, gestures and tools against the real library service."""
        from src.web.server import Handler
        original = Handler.dispatch
        prefs = {"pins":[]}
        for n in range(3):
            path = paths.MEDIA_DIR / f"海湾帆影 {n+1}.png"
            harbour_scene(n).save(path)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, "image", path.stat().st_size, 720, 440)
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,"image",mid)

        def dispatch(handler, write):
            if handler.path == "/phone/pins":
                if write:
                    prefs.update(json.loads(handler.rfile.read(int(handler.headers["Content-Length"]))))
                return handler.json(prefs)
            if handler.path == "/phone/progress":
                handler.rfile.read(int(handler.headers["Content-Length"]))
                return handler.json({"text":""})
            return original(handler,write)

        def width_ok():
            self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))

        with patch.object(Handler,'dispatch',dispatch):
            self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
            self.view.resize(390,844)
            self.page.setUrl(QUrl(self.url+'?phone=1#library'))
            self.wait_js("document.querySelector('#phone-nav [aria-current=page]') && document.querySelectorAll('.media-card').length===8")
            self.wait_js("[...document.querySelectorAll('.card-preview img')].slice(0,4).every(img=>img.naturalWidth)")
            self.js("""window.touch=(el,type,x,y=100)=>el.dispatchEvent(new PointerEvent(type,{
                bubbles:true,pointerType:'touch',pointerId:7,isPrimary:true,clientX:x,clientY:y}));
                const el=document.querySelector('.card-preview');
                touch(el,'pointerdown',85);touch(el,'pointermove',85,200);touch(el,'pointerup',85,200);""")
            QTest.qWait(510)
            self.assertTrue(self.js("return document.querySelector('#selection-bar').hidden"))
            width_ok()
            self.layout_guide_shot('phoneTouch-1')
            self.js("touch(document.querySelector('.card-preview'),'pointerdown',100)")
            self.wait_js("!document.querySelector('#selection-bar').hidden")
            self.js("""const [a,b]=document.querySelectorAll('.card-preview');
                touch(a,'pointerup',100);a.click();b.click()""")
            self.wait_js("!document.querySelector('#phone-compare').hidden && !document.querySelector('#detail').open")
            self.layout_guide_shot('phoneTouch-2')
            self.js("document.querySelector('#phone-compare').click()")
            self.wait_js("document.querySelectorAll('.work-item').length===2")
            self.js("document.querySelector('.work-form [type=submit]').click()")
            self.wait_js("document.querySelector('.work-comparison img')?.naturalWidth")
            width_ok()
            self.js("document.querySelector('#phone-nav [data-route=tools]').click()")
            self.wait_js("document.querySelectorAll('.tool-card').length===25 && !document.querySelector('.tool-sections').inert")
            self.js("document.querySelector('[data-pin=crop]').click()")
            self.wait_js("document.querySelector('.tool-card').dataset.route==='crop'")
            self.wait_js("document.querySelector('#toast').hidden")
            self.layout_guide_shot('phoneTools-1')
            self.assertEqual(prefs['pins'],['crop'])
            self.js("document.querySelector('.tool-card').click()")
            self.wait_js("document.querySelector('.workshop [data-library]')")
            self.js("document.querySelector('[data-library]').click()")
            self.wait_js("document.querySelector('[data-pick]')")
            width_ok()
            self.js("document.querySelector('[data-pick]').click()")
            self.wait_js("document.querySelector('.work-item')")
            self.js("""const fields=document.querySelector('.work-form').elements;
                fields.x.value=130;fields.width.value=480;fields.height.value=360;""")
            self.layout_guide_shot('phoneTools-2')
            self.js("document.querySelector('.work-form [type=submit]').click()")
            self.wait_js("document.querySelector('.work-results img')?.naturalWidth===480 && document.querySelector('[data-import-copy]')")
            self.wait_js("document.querySelector('#toast').hidden")
            self.layout_guide_shot('phoneTools-3')
            self.js("document.querySelector('#tools-back').click()")
            self.wait_js("document.querySelector('.tool-card')?.dataset.route==='crop'")
            self.js("document.querySelector('[data-route=duplicates]').click()")
            self.wait_js("document.querySelectorAll('[data-check]').length===2")
            self.js("document.querySelector('#phone-nav [data-route=library]').click()")
            self.wait_js("document.body.dataset.page==='library'")
            self.js("document.querySelector('.card-preview').click()")
            self.wait_js("document.querySelector('#detail[open] .detail-preview img')?.naturalWidth")
            self.js("""window.firstItem=location.hash;const preview=document.querySelector('.detail-preview img');
                touch(preview,'pointerdown',300);touch(preview,'pointerup',90);preview.click()""")
            self.wait_js("location.hash!==window.firstItem && document.querySelector('#detail').open && !document.querySelector('#lightbox').open")
            self.js("document.querySelector('[data-action=detail-close]').click()")
            self.wait_js("!document.querySelector('#detail').open")
            self.view.resize(320,640)
            QTest.qWait(150)
            width_ok()
            self.js("document.querySelector('#phone-nav [data-route=tools]').click()")
            self.wait_js("document.querySelector('.tool-card') && !document.querySelector('.tool-sections').inert")
            width_ok()
            for key in self.js("return [...document.querySelectorAll('.tool-card')].map(el=>el.dataset.route)"):
                with self.subTest(tool=key):
                    self.js(f"location.hash='#{key}'")
                    self.wait_js(f"document.body.dataset.page==='{key}' && document.querySelector('.work-config,.duplicate-tool,.source-finder')")
                    width_ok()

    def test_phone_update_on_connect_requires_a_newer_version_and_a_tap(self):
        from pathlib import Path
        from src.web.server import Handler
        assets=Path(__file__).resolve().parents[1]/'android/assets'
        original=Handler.dispatch
        release=dict(code=5, version='1.4', currentCode=4, current='1.3', available=True,
                     sha256='a'*64, size=15938355)
        installs,checks=[],[]
        def dispatch(handler, write):
            path=handler.path.split('?')[0]
            if path in ('/phone.js','/phone.css','/phone.html'):
                return handler.file(assets/path[1:])
            if handler.path.startswith(('/phone/','/api/phone/')):
                body=json.loads(handler.rfile.read(int(handler.headers.get('Content-Length',0))) or b'{}')
                if handler.path=='/phone/state':
                    return handler.json(dict(paired=True,address='192.168.1.20:8875',count=0,size=0,drafts=[]))
                if handler.path=='/phone/update':
                    checks.append(release.get('code'))
                    if release.get('error'):
                        return handler.json(release,403)
                    return handler.json(release)
                if handler.path=='/phone/install':
                    installs.append(body)
                    return handler.json(dict(permission=len(installs)<3))
                return handler.json(dict(items=[],drafts=[]))
            return original(handler,write)
        with patch.object(Handler,'dispatch',dispatch):
            self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
            self.view.resize(320,640)
            self.page.setUrl(QUrl(self.url+'phone.html'))
            self.wait_js("document.querySelector('#update:not([hidden])') && !document.querySelector('#enter').disabled")
            self.assertEqual(installs,[])
            self.assertTrue(self.js("""return document.querySelector('#version').textContent.includes('1.3') &&
                document.querySelector('#updateTitle').textContent.includes('1.4') && document.documentElement.scrollWidth<=innerWidth"""))
            self.layout_guide_shot('phoneUpdate-1')
            self.pointer_click('#install')
            self.wait_js("document.querySelector('#installState').textContent.includes('系统设置')")
            self.layout_guide_shot('phoneUpdate-2')
            self.js("window.phoneInstallAccess(false)")
            self.wait_js("document.querySelector('#installState').textContent.includes('已取消')")
            self.assertEqual(installs,[dict(sha256='a'*64)])
            self.pointer_click('#install')
            self.wait_js("document.querySelector('#installState').textContent.includes('系统设置')")
            self.js("window.phoneInstallAccess(true)")
            self.wait_js("document.querySelector('#installState').textContent.includes('系统安装界面')")
            self.assertEqual(installs,[dict(sha256='a'*64)]*3)
            self.pointer_click('#later')
            self.wait_js("document.querySelector('#phone-nav')")
            for index,remote in enumerate((4,3,None),start=2):
                if remote is None:
                    release.update(error='旧电脑端')
                else:
                    release.update(code=remote)
                self.page.setUrl(QUrl(self.url+'phone.html?test='+str(remote)))
                deadline=time.monotonic()+5
                while len(checks)<index and time.monotonic()<deadline:
                    QTest.qWait(25)
                self.assertEqual(len(checks),index)
                self.wait_js("location.pathname==='/' && document.querySelector('#phone-nav') && !location.search")
                self.assertEqual(len(installs),3)

    def test_phone_share_and_roam_video_poster(self):
        import subprocess
        from src.web.server import Handler
        ffmpeg=paths.find_tool('ffmpeg')
        if not ffmpeg:self.skipTest('Video fixture needs ffmpeg')
        calls=[]
        original=Handler.dispatch
        def dispatch(handler,write):
            if handler.path in ('/phone/share','/phone/progress'):
                body=json.loads(handler.rfile.read(int(handler.headers["Content-Length"])))
                if handler.path=='/phone/share': calls.append(body)
                return handler.json({'text':''})
            return original(handler,write)

        ids=[]
        for n in range(3):
            path=paths.MEDIA_DIR/f"帆船习作 {n+1}.png"
            harbour_scene(n).save(path)
            mid=self.db.insert_media(path.name,paths.to_rel(path),path.name,"image",path.stat().st_size,720,440)
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,"image",mid)
            ids.append(mid)
        gid=self.db.create_group('帆船习作',ids)
        self.addCleanup(self.db.delete_group,gid)
        path=paths.DATA_DIR/'share-frame.png'
        harbour_scene(2).save(path)
        clip=paths.MEDIA_DIR/'落日归帆.webm'
        subprocess.run([ffmpeg,'-y','-v','error','-loop','1','-framerate','4','-i',str(path),
                        '-t','5','-c:v','libvpx-vp9','-threads','1','-pix_fmt','yuv420p',str(clip)],check=True,timeout=25)
        mid=self.db.insert_media(clip.name,paths.to_rel(clip),clip.name,'video',clip.stat().st_size,720,440)
        self.addCleanup(self.db.delete_media,mid)
        self.assertTrue(generate_thumbnail(clip,'video',mid))

        def send(selector,body):
            self.wait_js(f"document.querySelector('{selector}')?.offsetWidth")
            self.assertTrue(self.js(f"""const r=document.querySelector('{selector}').getBoundingClientRect();
                return r.left>=0 && r.right<=innerWidth && document.documentElement.scrollWidth<=innerWidth"""))
            self.pointer_click(selector)
            for _ in range(80):
                if calls:break
                QTest.qWait(25)
            self.assertEqual(calls,[body])
            calls.clear()

        with patch.object(Handler,'dispatch',dispatch):
            self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
            self.view.resize(390,844)
            self.page.setUrl(QUrl(self.url+'?phone=1#roam'))
            self.wait_js("document.querySelector('#phone-nav [aria-current=page]')")
            self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery',q:'落日归帆'}))")
            card=f'.rv-gallery [data-rstar="{mid}"]'
            self.wait_js(f'document.querySelector({json.dumps(card)})')
            self.js(f'document.querySelector({json.dumps(card)}).previousElementSibling.click()')
            self.wait_js("document.querySelector('#roam-reader video')?.videoWidth===720")
            self.assertTrue(self.js(f"""const v=document.querySelector('#roam-reader video');
                return v.paused && v.getAttribute('poster')==='/thumb/{mid}' && v.getAttribute('src')==='/media/{mid}'"""))
            self.js("""document.body.classList.add('dark');window.loadedPoster=new Image();
                loadedPoster.src=document.querySelector('#roam-reader video').poster""")
            self.wait_js("loadedPoster.naturalWidth===256")
            if os.environ.get('MFM_LAYOUT_GUIDE_DIR'):QTest.qWait(1500)
            self.layout_guide_shot('phoneShare-1')
            send('[data-reader=share]',dict(id=mid))
            self.js("document.body.classList.remove('dark')")
            self.pointer_click('[data-reader=detail]')
            self.wait_js("document.querySelector('#detail[open] [data-action=phone-share]')")
            self.wait_js("document.querySelector('#detail video')?.videoWidth===720")
            if os.environ.get('MFM_LAYOUT_GUIDE_DIR'):QTest.qWait(1600)
            self.layout_guide_shot('phoneShare-2')
            send('#detail [data-action=phone-share]',dict(id=mid))
            self.pointer_click('[data-action=detail-close]')
            self.wait_js("!document.querySelector('#detail').open")
            self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery',q:'帆船习作'}))")
            card=f'.rv-gallery [data-rstar="{gid}"]'
            self.wait_js(f'document.querySelector({json.dumps(card)})')
            self.js(f'document.querySelector({json.dumps(card)}).previousElementSibling.click()')
            self.wait_js("document.querySelector('#roam-reader[open] [data-reader=share]')?.textContent.includes('整组')")
            self.view.resize(320,640)
            self.wait_js("innerWidth===320")
            send('[data-reader=share]',dict(id=gid,members=3))
            self.pointer_click('[data-reader=detail]')
            self.wait_js("document.querySelector('#group-browser[open] .vertical-pages img')?.naturalWidth")
            send('[data-group-action=share]',dict(id=gid,members=3))
            self.view.resize(390,844)
            self.wait_js("innerWidth===390 && document.querySelector('[data-group-action=info]').getBoundingClientRect().right<=390")
            self.layout_guide_shot('phoneShare-3')
            self.pointer_click('[data-group-action=info]')
            self.wait_js("document.querySelector('#detail[open] [data-action=phone-share]')")
            send('#detail [data-action=phone-share]',dict(id=gid,members=3))
            empty=self.db.create_group('空组',[])
            self.addCleanup(self.db.delete_group,empty)
            self.js(f"location.hash='library?item={empty}'")
            self.wait_js("document.querySelector('#group-browser[open] .group-toolbar strong')?.textContent==='空组'")
            self.assertFalse(self.js("return !!document.querySelector('[data-group-action=share]')"))

    def test_mobile_pairing_and_android_import_ui(self):
        """Render the APK assets at phone width with synthetic device and picker responses."""
        from src.web.server import Handler
        from pathlib import Path
        assets = Path(__file__).resolve().parents[1] / 'android/assets'
        tag = self.db.save_web_tag('博丽灵梦', aliases=['Hakurei Reimu'])
        self.addCleanup(self.db.delete_tag, tag)
        uid = 'a' * 32
        remote = 'pc-' + 'c' * 32
        inbox = dict(drafts=[],link={})
        sample = paths.MEDIA_DIR / "手机离线示例.png"
        harbour_scene(1).save(sample)
        calls = []
        original = Handler.dispatch
        state = dict(address='192.168.1.20:8875', paired=True, count=0, size=0, scope={}, drafts=[])
        computer = dict(addresses=['192.168.1.20'], address='192.168.1.20', enabled=True, port=8875,
                        code='', devices=[dict(id='00ab12cd',name='安卓平板')],error='')
        def dispatch(handler, write):
            path = handler.path.split('?')[0]
            if path in ('/phone.js','/phone.css','/phone.html'):
                return handler.file(assets / path[1:])
            if path.startswith('/staged/'):
                return handler.file(paths.MEDIA_DIR / 'single.png')
            if path.startswith(('/phone/', '/api/phone/')) or path in ('/api/editor/upload','/api/editor/draft','/api/editor/handoff',
                    '/api/editor/save','/api/mobile','/api/upload/start','/api/upload/file'):
                data = json.loads(handler.rfile.read(int(handler.headers.get('Content-Length',0))) or b'{}')
                calls.append((path,data))
                if path == '/api/mobile':
                    if data.get('action') == 'pair':
                        computer['code'] = '0123456789ABCDEF0123'
                    return handler.json(computer)
                if path == '/phone/state': return handler.json(state)
                if path == '/phone/shared': state['shared']=''
                if path == '/api/phone/drafts': return handler.json(inbox)
                if path == '/api/phone/link':
                    inbox.update(drafts=[dict(id=remote,name='春日画集',count=1,busy=False)],
                                 link=dict(message='获取完成，请在电脑待导入列表中打开。',pending=False))
                    return handler.json(inbox['link'])
                if path == '/api/editor/handoff':
                    return handler.json(dict(pending=True))
                if path.startswith(('/phone/file/', '/phone/thumb/')):
                    try:
                        return handler.file(sample)
                    except ConnectionError:
                        return  # Paging cancels old thumbnail requests.
                if path == '/phone/page':
                    offset = int(handler.path.split('offset=')[1])
                    return handler.json(dict(items=[dict(id=i,kind="image",name=f"海湾帆影 {i+1}")
                                                    for i in range(offset,min(state["count"],offset+60))]))
                if path == '/phone/scope': state['scope']=data
                if path == '/api/editor/upload':
                    return handler.json(dict(items=[dict(file='春日.png',original_name='春日.png',
                        alias='',tags=[],authors=[],links=[],media_type='image')],group_mode='individual'))
                if path == '/api/editor/save':
                    return handler.json(dict(finished=dict(status='completed',result=dict(imported=[1]))))
                return handler.json({})
            return original(handler,write)
        with patch.object(Handler,'dispatch',dispatch):
            self.js("location.hash='#settings'")
            self.wait_js("document.querySelector('[data-phone=pair]')")
            self.js("document.querySelector('[data-phone=pair]').click()")
            self.wait_js("document.querySelector('.phone-code')")
            self.js("document.querySelector('.phone-settings').scrollIntoView({block:'end'})")
            QTest.qWait(350)
            self.layout_guide_shot('phoneConnect-1','.phone-settings')
            self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
            self.view.resize(390,844)
            self.page.setUrl(QUrl(self.url+'phone.html#home'))
            self.wait_js("document.querySelector('#light.on')")
            self.view.resize(320,540)
            self.wait_js("innerWidth===320 && document.documentElement.scrollHeight>innerHeight")
            self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
            self.js("window.scrollTo(0,100)")
            self.wait_js("document.documentElement.dataset.mfmScroll==='moving'")
            self.assertEqual(self.js("return getComputedStyle(document.documentElement,'::-webkit-scrollbar').width"),"4px")
            self.wait_js("!document.documentElement.dataset.mfmScroll")
            self.js("window.scrollTo(0,0)")
            self.view.resize(390,844)
            self.wait_js("innerHeight===844")
            self.layout_guide_shot('phoneTouch-3')
            self.js("document.querySelector('#change').click()")
            self.layout_guide_shot('phoneConnect-2')
            self.js("document.querySelector('#change').click();document.querySelector('#configure').click()")
            self.wait_js("document.querySelector('#matches button')")
            self.js("document.querySelector('[data-kind=groups]').click()")
            self.wait_js("document.querySelector('#matches').textContent.includes('Reader group')")
            self.js("document.querySelector('[data-kind=tags]').click();document.querySelector('#keyword').focus()")
            for query in ('bllm', 'hr'):
                self.js(f"const q=document.querySelector('#keyword');q.value='{query}';q.dispatchEvent(new Event('input'))")
                self.wait_js("document.querySelectorAll('#matches button').length===1 && document.querySelector('#matches').textContent.includes('博丽灵梦')")
                self.js("const q=document.querySelector('#keyword');q.value='';q.dispatchEvent(new Event('input'))")
                self.wait_js("document.querySelectorAll('#matches button').length>1")
            QTest.keyClicks(self.view.focusProxy(),'Tag 013')
            QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Return)
            self.wait_js("document.querySelectorAll('#matches button').length===1 && document.querySelector('#matches').textContent.includes('013')")
            self.assertFalse(any(path=='/phone/scope' for path,_ in calls))
            self.js("document.querySelector('#favorites').click();document.querySelector('#matches button').click()")
            self.wait_js("document.querySelector('#chosen button')")
            self.js("const k=document.querySelector('#keyword');k.value='';k.dispatchEvent(new Event('input'))")
            self.wait_js("document.querySelectorAll('#matches button').length>1")
            self.js("document.querySelector('#scope').scrollIntoView({block:'center'})")
            self.layout_guide_shot('phoneOffline-1')
            self.js("document.querySelector('#scope .solid').click()")
            self.wait_js("document.querySelector('#scope').hidden")
            self.assertTrue(state['scope']['favorites'] and state['scope']['tags'])
            state.update(count=61,size=432700)
            self.js("window.phoneShared()")
            self.wait_js("document.querySelectorAll('#grid button').length===60")
            self.js("document.querySelector('#grid button:last-child').click()")
            self.wait_js("document.querySelector('#stage img')?.naturalWidth")
            self.js("document.querySelector('#nextItem').click()")
            self.wait_js("document.querySelector('#nextItem').disabled && document.querySelector('#position').textContent==='61 / 61'")
            self.js("document.querySelector('#previousItem').click()")
            self.wait_js("document.querySelector('#position').textContent==='60 / 61' && document.querySelector('#stage img')?.naturalWidth")
            self.layout_guide_shot('phoneTouch-4')
            self.layout_guide_shot('phoneShare-4')
            self.pointer_click('#share')
            for _ in range(80):
                if any(path=='/phone/share' for path,_ in calls):break
                QTest.qWait(25)
            self.assertEqual([body for path,body in calls if path=='/phone/share'],[dict(id=59,offline=True)])
            self.js("document.querySelector('#close').click()")
            state.update(count=0,size=0)
            state.update(shared='https://www.pixiv.net/artworks/151737034',
                         drafts=[dict(id=uid,name='春日.png',count=1,busy=False)])
            self.js("window.phoneShared()")
            self.wait_js("document.querySelector('#work').value.includes('pixiv.net')")
            self.layout_guide_shot('phoneLinks-1','#inbox')
            self.js("document.querySelector('#fetchWork').click()")
            self.wait_js("document.querySelector('#remoteDrafts button')")
            self.assertIn(('/api/phone/link',{'url':'https://www.pixiv.net/artworks/151737034'}),calls)
            self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
            self.js("document.querySelector('#inbox').scrollIntoView()")
            self.layout_guide_shot('phoneLinks-2')
            self.js("document.querySelector('#remoteDrafts button').click()")
            self.wait_js("document.querySelector('[data-editor=handoff]')?.textContent==='交回电脑'")
            self.assertTrue(self.js("return !!document.querySelector('#editor-ai-tool')"))
            self.js("document.querySelector('[data-editor=handoff]').click()")
            self.wait_js("document.querySelector('#modal').open && document.querySelector('#modal-submit').textContent==='交回电脑'")
            self.layout_guide_shot('phoneHandoff-2','#modal')
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("location.hash==='#library' && document.body.dataset.page==='library'")
            self.assertIn(('/api/editor/handoff',{'upload_id':remote}),calls)
            self.page.setUrl(QUrl(self.url+'phone.html#home'))
            self.wait_js("document.querySelector('#light.on') && !document.querySelector('#enter').disabled")
            self.js("document.querySelector('#enter').click()")
            self.wait_js("document.documentElement?.classList.contains('android') && document.querySelector('.media-card')")
            self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
            self.js("document.querySelector('#phone-open').click()")
            self.wait_js("document.querySelector('#phone-menu').open && document.querySelector('[data-route=settings] .nav-text').offsetWidth")
            self.layout_guide_shot('phoneLibrary-1')
            self.js("document.querySelector('[data-route=settings]').click()")
            self.wait_js("document.querySelector('.playback-fields')")
            self.assertFalse(self.js("return !!document.querySelector('#floating-enabled,#ai-settings,[data-action=shutdown],.phone-settings')"))
            self.js("location.hash='#library'")
            self.wait_js("!document.querySelector('#library-view').hidden")
            self.js(f"""document.querySelector('.media-card[data-id="{self.single}"] .card-preview').click()""")
            self.wait_js("document.querySelector('#detail').open && document.querySelector('[data-action=phone-save]')")
            self.js("document.querySelector('[data-action=phone-save]').click()")
            self.wait_js("document.querySelector('#toast').textContent.includes('离线保存范围')")
            self.assertIn(self.single,state['scope']['items'])
            self.js("document.querySelector('[data-action=detail-close]').click()")
            self.wait_js("!document.querySelector('#detail').open")
            self.js("document.querySelector('#import').click()")
            self.wait_js("document.querySelector('[data-action=phone-files]')")
            self.layout_guide_shot('phoneImport-1','#modal')
            self.js("document.querySelector('[data-action=phone-album]').click()")
            self.wait_js("!document.querySelector('#modal').open")
            self.js(f"window.phonePicked('{uid}')")
            self.wait_js("document.querySelector('#editor-save') && document.querySelector('.editor-preview img')?.naturalWidth")
            self.js("document.querySelector('[data-editor=handoff]').click()")
            self.wait_js("document.querySelector('#modal').open && document.querySelector('#modal-submit').textContent==='传到电脑待导入'")
            self.layout_guide_shot('phoneHandoff-1','#modal')
            self.js("document.querySelector('#modal-cancel').click()")
            self.wait_js("!document.querySelector('#modal').open")
            self.js("document.querySelector('#editor-save').click()")
            self.wait_js("document.querySelector('#modal').open && document.querySelector('#modal-submit').textContent==='确认导入'")
            self.layout_guide_shot('phoneImport-2','#modal')
            self.assertFalse(any(path in ('/api/upload/start','/api/upload/file','/api/editor/save') for path,_ in calls))
            self.assertIn(('/phone/pick',{'album':True}),calls)
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("location.hash==='#library'")
            self.assertEqual([v['upload_id'] for path,v in calls if path=='/api/editor/save'],[uid])

    def capture_editor_guide(self, mode='ai', directory_var='MFM_AI_GUIDE_DIR'):
        directory = os.environ.get(directory_var)
        if not directory:
            return
        import subprocess
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as profile:
            subprocess.run([test_support.node_executable(), str(Path(__file__).with_name('group_guide_capture.mjs')),
                            os.environ['MFM_GUIDE_BROWSER'], profile, self.url, str(self.gid), directory, mode,str(self.single)],
                           check=True, timeout=100)

    def test_ai_library_selection_and_grouped_review(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="vision"))
        self.js(f"for(const id of [{self.gid},{self.single}])document.querySelector('[data-select=\"'+id+'\"]').click();document.querySelector('#batch-ai').click()")
        self.wait_js("document.querySelector('[data-ai-scope]')?.value==='batch' && document.querySelector('[data-ai-op=run]')?.disabled===false")
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        self.assertTrue(self.js("return location.hash.startsWith('#batch-ai?') && document.querySelector('#editor-page').hidden && !document.querySelector('[data-field],#editor-links,#editor-bulk-tool')"))
        self.assertTrue(self.js("return !document.querySelector('.sidebar').getClientRects().length && getComputedStyle(document.querySelector('.workspace')).marginLeft==='0px'"))
        self.wait_js("document.querySelectorAll('[data-batch-work]').length===30")
        click('.batch-pages [data-page="2"]:not(:disabled)')
        self.wait_js("document.querySelectorAll('[data-batch-work]').length===6")
        click(f'[data-batch-work="{self.members[-1]}"]')
        self.assertEqual(self.js("return document.querySelector('.batch-player img').getAttribute('src')"),'/media/'+str(self.members[-1]))
        seen=[]
        original=self.service.ai_tag
        def record(profile,body):
            seen.append((body["media_id"],body.get("group_id")))
            return original(profile,body)
        def generate(profile,prompt,jpeg,**kwargs):
            title=json.loads(prompt.split('Input data:\n')[1])['title']
            if title.startswith('page-') and title!='page-64.png':return '{"suggestions":[]}'
            return json.dumps(dict(suggestions=[dict(action='add',name='Blue Background',category='general',reason='蓝色背景'),
                                                dict(action='add',name='simple_background',category='general',reason='背景简单')]))
        with patch.object(ai_api,'generate',side_effect=generate),patch.object(self.service,'ai_tag',side_effect=record):
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('[data-ai-op=batch-review]')?.disabled===false",timeout=60)
            self.assertCountEqual(seen,[(self.single,None),*((mid,self.gid) for mid in self.members)])
            self.capture_editor_guide('library-ai','MFM_LIBRARY_AI_GUIDE_DIR')
        click('[data-batch-filter=pending]')
        self.assertEqual(self.js("return document.querySelectorAll('[data-batch-work]').length"),2)
        click(f'[data-batch-work="{self.single}"]')
        self.assertEqual(self.js("return document.querySelector('.batch-name').textContent"),self.js("return document.querySelector('.ai-review-name').textContent"))
        click('[data-ai-op=batch-review]')
        self.wait_js("document.querySelectorAll('[data-batch-row]').length===2")
        self.assertIn('2 件作品',self.js("return document.querySelector('#ai-batch-rows strong').textContent"))
        click('[data-batch-row="0"]');click('#modal-submit')
        self.wait_js("document.querySelectorAll('.ai-proposal').length===1 && document.querySelector('.ai-proposal').textContent==='simple_background'")
        click('[data-ai-op=batch-review]')
        self.js("document.querySelector('#ai-batch-action').value='reject'")
        click('[data-batch-row="0"]');click('#modal-submit')
        self.wait_js("!document.querySelector('.ai-proposal')")
        self.assertIsNone(self.db.find_tag("blue_background",None))
        click('#editor-save');click('#modal-submit')
        self.wait_js("document.body.dataset.page==='library' && !document.querySelector('#selection-bar').hidden && document.querySelectorAll('[data-select]:checked').length===2")
        self.assertTrue(self.js("return !!document.querySelector('.sidebar').getClientRects().length"))
        tid=next(t['id'] for t in self.db.list_tags() if t['name']=='blue_background')
        self.addCleanup(self.db.delete_tag,tid)
        self.assertTrue(all(tid in self.db.get_tag_ids_for_media(mid) for mid in (self.single,self.members[-1])))
        self.assertNotIn(tid,self.db.get_tag_ids_for_media(self.members[0]))

    def test_ai_resume_usage_and_refresh(self):
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        if directory:=os.environ.get('MFM_RULE_GUIDE_DIR'):
            self.view.resize(1800,1450)
            self.view.setZoomFactor(1.25)
        store.change(dict(name="演示视觉连接", format="responses", base="http://localhost:11434/v1", model="vision"))
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        def infer(profile, path, body=None):
            self.assertEqual(path, "responses")
            time.sleep(0.35)  # Allow the UI to stop while the first request is in flight.
            return {"output":[{"content":[{"type":"output_text","text":'{"new":{"general":["晴空"]}}'}]}],
                    "usage":{"input_tokens":1600, "input_tokens_details":{"cached_tokens":1024},
                             "output_tokens":80, "output_tokens_details":{"reasoning_tokens":24}}}
        click(f'[data-select="{self.gid}"]')
        click('#batch-ai')
        self.wait_js("document.querySelectorAll('[data-batch-work]').length===30 && document.querySelector('[data-ai-op=run]')?.disabled===false")
        self.js("const s=document.querySelector('[data-ai-scope]');s.value='selected';s.dispatchEvent(new Event('change',{bubbles:true}))")
        for mid in self.members[:2]:
            self.wait_js(f"!!document.querySelector('[data-ai-work=\"{mid}\"]')")
            click(f'[data-ai-work="{mid}"]')
        with patch.object(ai_api, "request", side_effect=infer) as inference:
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('.ai-status').textContent.includes('正在处理')")
            click('[data-ai-op=stop]')
            self.wait_js("document.querySelector('[data-ai-op=run]')?.textContent==='继续未完成'")
            self.assertEqual(inference.call_count, 1)
            if directory:
                self.capture_rule_panel(directory,'aiUsage-1','.batch-setup')
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('.ai-usage')?.textContent.includes('本地复用 1 件')")
            self.assertEqual(inference.call_count, 2)
            self.assertIn("64.00%", self.js("return document.querySelector('.ai-usage').textContent"))
            self.assertIn("60.95%", self.js("return document.querySelector('.ai-usage').textContent"))
            if directory:
                self.capture_rule_panel(directory,'aiUsage-2','.batch-setup')
            click(f'[data-batch-work="{self.members[0]}"]')
            self.wait_js("!!document.querySelector('[data-proposal]')")
            click('[data-proposal]');click('[data-ai-op=reject]')
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('.ai-usage')?.textContent.includes('本地复用 2 件')")
            self.assertFalse(self.js("return !!document.querySelector('[data-proposal]')"))
            self.assertEqual(inference.call_count, 2)
            click('[data-ai-op=refresh-analysis]')
            self.wait_js("document.querySelector('.ai-usage')?.textContent.includes('成功请求 2 次')")
            self.assertEqual(inference.call_count, 4)
            self.assertTrue(self.js("return !!document.querySelector('[data-proposal]')"))
            self.capture_editor_guide('usage','MFM_AI_USAGE_GUIDE_DIR')
            self.assertGreaterEqual(self.js("return document.querySelectorAll('.ai-usage dt + dd').length"),8)
            if os.environ.get('MFM_LAYOUT_GUIDE_DIR'):
                self.js("document.querySelector('.ai-usage').scrollIntoView({block:'center'})")
                self.layout_guide_shot('aiUsage-2','.ai-usage')

    def test_ai_library_queue_subset_and_discard(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="vision"))
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        click(f'[data-select="{self.gid}"]');click('#batch-ai')
        self.wait_js("document.querySelectorAll('[data-batch-work]').length===30 && document.querySelector('[data-ai-op=run]')?.disabled===false")
        self.view.resize(390,850)
        self.wait_js("innerWidth<=400")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth+1 && !document.querySelector('.sidebar').getClientRects().length"))
        self.js("const scope=document.querySelector('[data-ai-scope]');scope.value='selected';scope.dispatchEvent(new Event('change',{bubbles:true}));")
        self.assertTrue(self.js("return document.querySelector('[data-ai-op=run]').disabled"))
        click(f'[data-ai-work="{self.members[0]}"]')
        click('.batch-pages [data-page="2"]:not(:disabled)')
        self.wait_js("document.querySelectorAll('[data-batch-work]').length===5")
        click(f'[data-ai-work="{self.members[-1]}"]')
        with patch.object(ai_api,'generate',return_value='{"suggestions":[{"action":"add","name":"Test Queue Draft","category":"general"}]}') as model:
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('[data-ai-op=batch-review]')?.disabled===false")
            self.assertEqual(model.call_count,2)
        click('[data-batch-filter=pending]')
        click(f'[data-batch-work="{self.members[-1]}"]')
        self.assertEqual(self.js("return document.querySelector('.ai-review-name').textContent"),'page-64.png')
        click('[data-ai-op=all]')
        self.wait_js("!document.querySelector('#editor-save').disabled && !document.querySelector('.ai-proposal')")
        click('[data-batch-filter=all]')
        self.wait_js("document.querySelector('.batch-tags').textContent.includes('test_queue_draft')")
        self.assertEqual(self.js("return document.querySelector('.batch-player').dataset.mediaId"),str(self.members[-1]))
        click('[data-editor=cancel]')
        self.answer_dialog(False)
        self.assertTrue(self.js("return location.hash.startsWith('#batch-ai?')"))
        click('[data-editor=cancel]')
        self.answer_dialog()
        self.wait_js("document.body.dataset.page==='library' && document.querySelectorAll('[data-select]:checked').length===1")
        self.assertFalse(any(t['name']=='test_queue_draft' for t in self.db.list_tags()))

    def test_ai_library_preview_releases_previous_player(self):
        import wave
        sound=paths.MEDIA_DIR/'batch-preview.wav'
        with wave.open(str(sound),'wb') as audio:
            audio.setparams((1,2,8000,0,'NONE','not compressed'))
            audio.writeframes(bytes(1600))
        mid=self.db.insert_media(sound.name,paths.to_rel(sound),sound.name,'audio',sound.stat().st_size)
        self.addCleanup(self.db.delete_media,mid)
        self.js(f"location.hash='#edit?ids={self.single},{mid}&tool=ai-selection'")
        self.wait_js("location.hash.startsWith('#batch-ai?') && document.querySelectorAll('[data-batch-work]').length===2")
        for _ in range(2):
            self.js(f"document.querySelector('[data-batch-work=\"{mid}\"]').click()")
            self.wait_js("document.querySelector('.batch-player audio')?.readyState>=1")
            self.assertEqual(self.js("return document.querySelectorAll('.batch-preview .playback-options').length"),1)
            self.js(f"document.querySelector('[data-batch-work=\"{self.single}\"]').click()")
            self.wait_js("!!document.querySelector('.batch-player img') && !document.querySelector('.batch-preview .playback-options,.batch-player audio')")

    def test_ai_tag_manager_organizes_without_media(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="vision"))
        category=self.db.save_web_category('场景',color='#8dc9ac')
        self.addCleanup(self.db.delete_category,category)
        role=self.db.get_or_create_category('角色')
        self.addCleanup(self.db.delete_category,role)
        tags=[self.db.get_or_create_tag(n,role if n=='格温' else category) for n in ('晴空','clear_sky','格温','雪夜街道')]
        self.db.save_web_tag('格温',tags[2],'角色',aliases=['Gwen(LoL)'])
        for tid in tags:self.addCleanup(self.db.delete_tag,tid)
        self.db.add_tags_to_medias([self.single],[tags[0]])
        self.page.setUrl(QUrl(self.url+'?organize#manage'))
        self.wait_js(f"!!document.querySelector('[data-category=\"{category}\"]')")
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        for tid in tags:
            while not self.js(f"return !!document.querySelector('[data-select-tag=\"{tid}\"]')"):
                next_page='[data-tag-action=page][data-page-step="1"]:not(:disabled)'
                self.assertTrue(self.js(f"return !!document.querySelector('{next_page}')"))
                click(next_page)
            click(f'[data-select-tag="{tid}"]')
            first_page='[data-tag-action=page][data-page="0"]:not(:disabled)'
            if self.js(f"return !!document.querySelector('{first_page}')"):
                click(first_page)
        proposals=[['merge',tags[0],tags[1],'名称含义相同'],
                   ['rename',tags[2],'格温(英雄联盟)','同类名称 Gwen(LoL) 指向《英雄联盟》，可区分同名角色。'],
                   ['move',tags[1],'天气','按天气特征归类'],
                   ['split',tags[3],[['雪夜','场景'],['街道','场景']],'分别保留天气情境与地点，方便独立检索']]
        def simulate(profile,*args,**kwargs):
            profile["token_counts"].update(input=1600,cached=1024,output=80,reasoning=24)
            output=json.dumps(dict(suggestions=proposals),ensure_ascii=False,separators=(',',':'))
            profile['activity']('summary','已对照标签名称、所属分类和同类名称。')
            profile['activity']('output',output)
            return output
        with patch.object(ai_api,'generate',side_effect=simulate) as model:
            click('[data-tag-action=ai-organize]')
            self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
            with patch.object(ai_api,'models',return_value=['vision','text-demo']):
                self.capture_editor_guide('tag-model','MFM_CONNECTION_GUIDE_DIR')
                click('#tag-ai-refresh')
                self.wait_js("document.querySelector('#tag-ai-model').options.length===2")
            self.js("const m=document.querySelector('#tag-ai-model');m.value='text-demo';m.dispatchEvent(new Event('change',{bubbles:true}));")
            click('#modal-submit')
            self.wait_js("document.querySelectorAll('[data-org-row]').length===4")
            self.assertIn('60.95%',self.js("return document.querySelector('#org-events').textContent"))
            self.assertEqual(model.call_args.args[0]['model'],'text-demo')
            self.assertEqual(store.public()[0]['model'],'vision')
            self.assertIsNone(model.call_args.args[2])
            self.assertEqual({t[0] for t in json.loads(model.call_args.args[1].split('Input data:\n')[1])['tags']},set(tags))
            self.assertEqual(self.js('''
                const row=document.querySelector('[data-org-row="1"]').closest('article');
                return [...row.querySelectorAll('.org-field')].map(f=>[f.firstElementChild.textContent,f.lastElementChild.textContent]);
            '''),[['当前标签名','格温'],['建议标签名','格温(英雄联盟)'],['所属分类','角色'],['现有同类名称','Gwen(LoL)']])
            self.assertTrue(self.js('''
                const reason=document.querySelector('.org-reason');
                const original=document.body.classList.contains('dark');
                try {
                  return [false,true].every(dark=>{
                    document.body.classList.toggle('dark',dark);
                    const css=getComputedStyle(reason);
                    return reason.querySelector('strong').textContent==='建议理由' &&
                      parseFloat(css.borderInlineStartWidth)>=2 &&
                      css.color!==getComputedStyle(document.querySelector('.org-field dt')).color;
                  });
                } finally { document.body.classList.toggle('dark',original); }
            '''))
            click('#org-exit')
            if self.js("return !!document.querySelector('#action-confirm')"):
                self.answer_dialog()
            self.wait_js("location.hash==='#manage' && !document.querySelector('[data-tag-action=ai-organize]').closest('[hidden]')")
            self.assertIsNotNone(self.db.get_tag(tags[0]))
            self.capture_editor_guide('organize-tags','MFM_TAG_ORGANIZE_GUIDE_DIR')
            click('[data-tag-action=ai-organize]')
            self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false");click('#modal-submit')
            self.wait_js("!!document.querySelector('[data-org-row]')")
            click('[data-org-row="0"]');click('#org-save')
            self.wait_js("document.querySelector('#org-receipt')?.textContent.includes('还有 2 条待审核')")
            self.assertTrue(self.js("return document.querySelector('#org-rows').textContent.includes('标签已变更，请重新整理') && !document.querySelector('#org-review').inert"))
            self.js("location.hash='#library'")
            self.wait_js("document.body.dataset.page==='library' && !document.querySelector('#review-link').hidden")
            with self.assertRaisesRegex(ValueError,'标签整理'):
                self.service.post('/api/manage',dict(kind='tag',name='阻止并发改名',id=tags[2]))
            click('#review-link')
            self.wait_js("document.body.dataset.page==='tag-review' && document.querySelectorAll('[data-org-row]').length===2")
            click('#org-all');click('#org-save')
            self.wait_js("document.querySelector('#org-receipt')?.textContent==='已保存 2 条建议'")
            self.assertIn('离开此页会自动结束整理',self.js("return document.querySelector('#org-state').textContent"))
            if output := os.environ.get('MFM_FINISHED_REVIEW_GUIDE_DIR'):
                self.wait_js("!document.querySelector('.action-feedback:popover-open')",timeout=9)
                QTest.qWait(200)
                x,y,w,h=self.js("const r=document.querySelector('.org-footer').getBoundingClientRect();return [r.x,r.y,r.width,r.height].map(Math.round)")
                self.assertTrue(self.view.grab().copy(x,y,w,h).save(os.path.join(output,'aiTagOrganize-3.webp'),'WEBP',95))
            self.js("history.back()")
            self.wait_js("document.body.dataset.page==='library' && document.querySelector('#review-link').hidden && !document.querySelector('#org-save')")
        self.assertEqual(self.db.get_tag_ids_for_media(self.single)&set(tags),{tags[1]})
        self.assertEqual(self.db.tag_editor_state(tags[1])['category_name'],'场景')
        self.assertEqual(self.db.tag_editor_state(tags[2])['name'],'格温(英雄联盟)')
        self.assertEqual(self.db.find_tag('晴空',None)['id'],tags[1])
        for name in ('雪夜','街道'):
            child=self.db.find_tag(name,category)['id']
            self.addCleanup(self.db.delete_tag,child)
            self.assertNotIn(child,self.db.get_tag_ids_for_media(self.single))

    def test_ai_whole_library_reviews_pages_from_one_text_request(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="text"))
        if directory:=os.environ.get('MFM_RULE_GUIDE_DIR'):
            self.view.resize(1600,1450)
            self.view.setZoomFactor(1.25)
        self.page.setUrl(QUrl(self.url+'#manage'))
        self.wait_js("!!document.querySelector('[data-tag-action=ai-organize]')")
        self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
        self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
        self.assertEqual(self.js("return document.querySelector('#tag-ai-scope').value"),'all')
        self.assertEqual(self.js("return document.querySelector('#tag-ai-effort').value"),'auto_min')
        self.assertTrue(self.js("return document.querySelector('#tag-ai-compact').checked"))
        if directory:
            self.capture_rule_panel(directory,'aiTagOrganize-1','#modal')
        seen=set()
        def model(profile,prompt,jpeg,**kwargs):
            self.assertIsNone(jpeg)
            data=json.loads(prompt.split("Input data:\n")[1])
            seen.update(t[0] for t in data['tags'])
            return json.dumps(dict(suggestions=[["move",[t[0] for t in data["tags"][:80]],"测试分类","分类"]]))
        with patch.object(ai_api,'generate',side_effect=model) as inference:
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("document.querySelectorAll('[data-org-row]').length===60")
            self.js("document.querySelector('#org-all').click();document.querySelector('[data-review-page][data-page-step=\"1\"]').click()")
            self.assertEqual(self.js("return document.querySelectorAll('[data-org-row]:checked').length"),20)
            self.js("document.querySelector('[data-org-row]').click();document.querySelector('[data-review-page][data-page-step=\"-1\"]').click()")
            self.assertEqual(self.js("return document.querySelectorAll('[data-org-row]:checked').length"),60)
            self.assertTrue(self.js("return document.querySelector('#org-all').indeterminate"))
            inference.assert_called_once()
        self.assertEqual(seen,{t['id'] for t in self.db.list_tags()})
        self.js("document.querySelector('#org-exit').click()")
        self.answer_dialog()
        self.wait_js("document.body.dataset.page==='manage'")
        with patch.object(ai_api,'generate',side_effect=model) as inference:
            for force in (False,True):
                self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
                self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
                if force:
                    self.js("document.querySelector('#tag-ai-force').click()")
                self.js("document.querySelector('#modal-submit').click()")
                self.wait_js("document.querySelectorAll('[data-org-row]').length===60")
                self.assertEqual(inference.call_count,int(force))
                self.assertEqual(self.js("return document.querySelector('#org-events').textContent.includes('复用本地')"),not force)
                self.assertEqual(self.js("return document.querySelector('#org-events').textContent.includes('等待模型回复')"),force)
                self.js("document.querySelector('#org-exit').click()")
                self.answer_dialog()
                self.wait_js("document.body.dataset.page==='manage'")
        self.js("document.querySelector('#tags-select-page').click();"
                "document.querySelector('[data-tag-action=page][data-page-step=\"1\"]').click();document.querySelector('#tags-select-page').click()")
        self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
        self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
        self.assertEqual(self.js("return document.querySelector('#tag-ai-scope').selectedOptions[0].textContent"),"勾选的标签（120）")
        self.js("""document.querySelector('#tag-ai-rule').value='accurate';
            document.querySelector('#tag-ai-effort').value='auto_high';
            document.querySelector('#tag-ai-compact').click()""")
        with patch.object(ai_api,"generate",return_value='{"suggestions":[]}') as inference:
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("document.querySelector('#org-note')?.textContent.includes('没有需要修改的标签')")
            tags=json.loads(inference.call_args.args[1].split("Input data:\n")[1])["tags"]
            self.assertEqual(len(tags),120)
            self.assertIn("name",tags[0])
            self.assertIn("逐项核对依据",inference.call_args.kwargs["prefix"])
            self.js("location.hash='#manage'")
            self.wait_js("document.body.dataset.page==='manage' && document.querySelector('#review-link').hidden")
            self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
            self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
            self.assertEqual(self.js("return document.querySelector('#tag-ai-rule').value"),'accurate')
            self.assertEqual(self.js("return document.querySelector('#tag-ai-effort').value"),'auto_high')
            self.assertFalse(self.js("return document.querySelector('#tag-ai-compact').checked"))

    def test_ai_review_final_frame_follows_long_output(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="text"))
        self.page.setUrl(QUrl(self.url+'#manage'))
        self.wait_js("!!document.querySelector('[data-tag-action=ai-organize]')")
        self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
        self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
        # Deliver the last output and validation result in the same animation frame.
        self.js("""const original=window.fetch;
            window.fetch=async(url,options)=>{
                const response=await original(url,options);
                return url==='/api/ai/organize-tags/stream'?new Response(await response.arrayBuffer()):response;
            }""")
        def model(profile,*args,**kwargs):
            rows=[["rename",self.tags[0],"新名称","规范写法"]]+[["move",tid,"新分类","文字"*120] for tid in self.tags[1:]]
            answer=json.dumps(dict(suggestions=rows),ensure_ascii=False)
            self.assertGreater(len(answer),32000)
            profile["activity"]("output",answer)
            return answer
        with patch.object(ai_api,'generate',side_effect=model):
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("""document.querySelector('#org-output')?.textContent.endsWith(']]}') &&
                document.querySelector('.org-row')""")
            # The first operation was outside the preview, but must still be reviewable.
            self.assertIn('新名称',self.js("return document.querySelector('#org-rows').textContent"))
            distance=self.js("""const s=document.querySelector('#org-activity .org-scroll');
                return s.scrollHeight-s.clientHeight-s.scrollTop""")
            status=self.js("return document.querySelector('#org-output-status').textContent")
            self.js("document.querySelector('#org-exit').click()")
            self.answer_dialog()
            self.wait_js("document.body.dataset.page==='manage'")
            self.assertLessEqual(distance,1)
            self.assertIn('已完成校验',status)
            self.assertIn('32,000',status)

    def test_ai_review_deepseek_activity(self):
        import io
        from email.message import Message
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="文本模型"))
        self.view.resize(1360,940)
        self.page.setUrl(QUrl(self.url+'?activity#manage'))
        self.wait_js("document.querySelector('[data-tag-action=ai-organize]')")
        self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
        self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
        resume,finish=threading.Event(),threading.Event()
        def packet(kind,**kw):
            return ('data: '+json.dumps(dict(type='response.'+kind,**kw))+'\n\n').encode()
        first=(packet('created',response=dict(model='deepseek-v4-pro'))+
               packet('reasoning_text.delta',output_index=0,delta='正在核对「晴空」和「晴天」的分类。两者含义接近，需要先查看同类名称。')+
               packet('output_item.added',output_index=1,item=dict(type='function_call',name='lookup_tags',call_id='call_01'))+
               packet('function_call_arguments.delta',output_index=1,delta='{"标签":')+
               packet('function_call_arguments.delta',output_index=1,delta='["晴空","晴天"]}'))
        middle=packet('reasoning_text.delta',output_index=2,delta='检查同类名称。\n'*5200+'<img src=x>')
        last=(packet('output_text.delta',delta='{"suggestions":[]}')+packet('completed',response=dict(status='completed',
              usage=dict(input_tokens=1600,output_tokens=200,input_tokens_details=dict(cached_tokens=1200),
                         output_tokens_details=dict(reasoning_tokens=145)))))
        class ModelStream(io.BytesIO):
            headers=Message()
            headers['Content-Type']='text/event-stream'
            def readline(self,*args):
                if self.tell()==len(first):resume.wait(20)
                elif self.tell()==len(first+middle):finish.wait(20)
                return super().readline(*args)
        with patch.object(ai_api,'build_opener') as opener:
            opener.return_value.open.return_value=ModelStream(first+middle+last)
            try:
                self.js("document.querySelector('#tag-ai-force').checked=true;document.querySelector('#modal-submit').click()")
                self.wait_js("document.querySelector('#org-tools')?.textContent.includes('晴天')")
                self.assertTrue(self.js("""return document.querySelector('#org-activity').dataset.provider==='deepseek' &&
                    document.querySelector('#org-reasoning').textContent.includes('晴空') &&
                    document.querySelector('#org-tools-count').textContent==='1 次' &&
                    document.querySelector('#org-activity [data-guide-topic=aiTagActivity]') &&
                    document.querySelector('#org-output').textContent==='' && document.querySelector('#org-save').disabled"""))
                if os.environ.get('MFM_LAYOUT_GUIDE_DIR'):
                    self.wait_js("document.querySelector('#org-clock').textContent!=='00:00'")
                    self.layout_guide_shot('aiTagActivity-1','#tag-review-root')
                resume.set()
                self.wait_js("document.querySelector('#org-reasoning').textContent.includes('32,000')")
                self.assertTrue(self.js("""const pane=document.querySelector('#org-activity .org-scroll');
                    pane.scrollTop=0;return !pane.querySelector('img')&&pane.scrollHeight>pane.clientHeight"""))
                self.wait_js("!document.querySelector('#org-latest').hidden")
            finally:
                resume.set()
                finish.set()
            self.wait_js("document.querySelector('#org-activity').dataset.finished==='ok'")
            self.assertEqual(self.js("return document.querySelector('#org-activity .org-scroll').scrollTop"),0)
            self.assertIn('75.0%',self.js("return document.querySelector('#org-usage').textContent"))
            self.pointer_click('#org-latest')
            self.wait_js("document.querySelector('#org-latest').hidden")
            self.assertEqual(self.js("return document.querySelector('#org-output').textContent"),'{"suggestions":[]}')
            self.js("document.querySelector('#org-exit').click()")
            self.wait_js("document.body.dataset.page==='manage'")

    def test_ai_review_deepseek_phone(self):
        from src.web.server import Handler
        original=Handler.dispatch
        def dispatch(handler,write):
            if handler.path=="/phone/progress":
                handler.rfile.read(int(handler.headers["Content-Length"]))
                return handler.json({"text":""})
            return original(handler,write)
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",
                          model="deepseek-ai/DeepSeek-R1"))
        def model(profile,*args,**kwargs):
            emit=profile["activity"]
            emit("connection",dict(format="chat",stream=True))
            emit("reasoning","对照标签名称与原有分类，检查是否有同义写法。")
            emit("finish","stop")
            profile["token_counts"].update(input=1600,cached=1200,uncached=400,output=185,reasoning=78)
            emit("output",'{"suggestions":[]}')
            return '{"suggestions":[]}'
        with patch.object(Handler,"dispatch",dispatch),patch.object(ai_api,'generate',side_effect=model):
            self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
            self.view.resize(390,980)
            self.page.setUrl(QUrl(self.url+'?phone=activity#manage'))
            self.wait_js("document.querySelector('.android [data-tag-action=ai-organize]')")
            self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
            self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("document.querySelector('#org-activity')?.dataset.finished==='ok' && !document.querySelector('#org-review').hidden")
            self.pointer_click('[data-pane=activity]')
            self.wait_js("document.querySelector('#org-activity[data-provider=deepseek]')?.clientWidth>0")
            self.assertTrue(self.js("""const f=document.querySelector('.action-feedback');
                return !f||f.getBoundingClientRect().bottom<=document.querySelector('#org-exit').getBoundingClientRect().top"""))
            if os.environ.get('MFM_LAYOUT_GUIDE_DIR'):
                self.wait_js("!document.querySelector('.action-feedback:popover-open')")
            self.js("document.querySelector('#org-activity .org-scroll').scrollTop=0")
            self.assertTrue(self.js("""return document.querySelector('#org-usage').textContent.includes('75.0%')&&
                document.querySelector('#org-mode').textContent.includes('DeepSeek') &&
                document.documentElement.scrollWidth===innerWidth"""))
            self.layout_guide_shot('aiTagActivity-2','#tag-review-root')
            self.view.resize(320,660)
            self.wait_js("innerWidth===320 && document.documentElement.scrollWidth===innerWidth")
            self.js("document.querySelector('#org-reasoning-title').scrollIntoView({block:'center'})")
            self.pointer_click('#org-reasoning-title')
            self.wait_js("!document.querySelector('#org-reasoning').parentElement.open")
            self.pointer_click('[data-pane=review]')
            self.wait_js("document.querySelector('#org-activity').hidden")
            self.js("window.lastActivityScroll=document.querySelector('#org-activity .org-scroll')")
            self.js("document.querySelector('#org-exit').click()")
            self.wait_js("document.body.dataset.page==='manage' && !document.querySelector('#org-activity')")
            # A scroll event queued before exit can arrive after the review DOM is gone.
            self.js("lastActivityScroll.dispatchEvent(new Event('scroll'));delete window.lastActivityScroll")

    def test_ai_review_window_stream_and_layout(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="text"))
        self.page.setUrl(QUrl(self.url+'#manage'))
        self.wait_js("!!document.querySelector('[data-tag-action=ai-organize]')")
        self.js("document.querySelector('[data-tag-action=ai-organize]').click()")
        self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
        release=threading.Event()
        def model(profile,*args,**kwargs):
            emit=profile['activity']
            emit('summary','合成测试摘要')
            emit('tool','测试工具')
            emit('output','{"suggestions":')
            release.wait(20)
            raise ValueError('模型回复中断')
        with patch.object(ai_api,'generate',side_effect=model) as inference:
            try:
                self.js("document.querySelector('#modal-submit').click()")
                self.wait_js("document.querySelector('#org-output')?.textContent.includes('suggestions')")
                self.assertTrue(self.js("return location.hash==='#tag-review' && !document.querySelector('#tag-review-root').hidden"))
                self.assertEqual(self.js("return document.querySelector('#org-activity').dataset.provider"),'default')
                self.assertTrue(self.js("return document.querySelector('#org-summary').textContent.includes('合成测试摘要') && document.querySelector('#org-events').textContent.includes('测试工具') && document.querySelector('#org-save').disabled"))
                self.wait_js("!document.querySelector('.org-divider').hidden")
                x,y,width=self.js("const r=document.querySelector('.org-divider').getBoundingClientRect();return [r.x+r.width/2,r.y+60,document.querySelector('#org-activity').clientWidth]")
                start=QPoint(round(x),round(y))
                end=start+QPoint(100,0)
                target=self.view.focusProxy()
                QTest.mousePress(target,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start)
                QTest.mouseMove(target,end)
                QTest.mouseRelease(target,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,end)
                self.wait_js(f"document.querySelector('#org-activity').clientWidth>={width+90}")
                for key,side,minimum in [('Home','activity',260),('End','review',340)]:
                    self.assertEqual(self.js(f"document.querySelector('.org-divider').dispatchEvent(new KeyboardEvent('keydown',{{key:'{key}'}}));return document.querySelector('#org-{side}').clientWidth"),minimum)
                self.js("document.querySelector('[data-pane=activity]').click()")
                self.assertTrue(self.js("return document.querySelector('#org-activity').hidden && document.querySelector('.org-divider').hidden"))
                self.js("document.querySelector('[data-pane=activity]').click()")
                self.assertFalse(self.js("return document.querySelector('.org-divider').hidden"))
                self.view.resize(390,750)
                self.wait_js("innerWidth===390 && document.querySelector('.org-divider').hidden")
                self.js("document.querySelector('[data-pane=review]').click()")
                self.assertTrue(self.js("return document.querySelector('#org-activity').hidden && document.documentElement.scrollWidth===390"))
                self.js("location.hash='#library'")
                self.wait_js("document.body.dataset.page==='library' && document.querySelector('#tag-review-root').hidden")
                self.pointer_click('#import')
                self.wait_js("document.querySelector('.action-feedback')?.textContent.includes('正在使用标签库')")
                with self.assertRaisesRegex(ValueError,'标签整理'):
                    self.service.post('/api/upload/start',{})
            finally:
                release.set()
            self.wait_js("document.querySelector('#review-link').textContent.includes('生成未完成')")
            self.assertTrue(self.js("return location.hash==='#library' && !document.querySelector('#import').hasAttribute('data-review-locked')"))
            self.js("document.querySelector('#review-link').click()")
            self.wait_js("document.querySelector('#org-note')?.textContent.includes('模型回复中断')")
            self.assertIn('模型回复中断',self.js("return document.querySelector('#org-output-status').textContent"))
            self.assertTrue(self.js("return document.querySelector('#org-save').disabled"))
            inference.assert_called_once()

    def test_ai_review_window_saves_and_updates_category_page(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="text"))
        tid=self.db.get_or_create_tag('合成样例')
        self.addCleanup(self.db.delete_tag,tid)
        self.page.setUrl(QUrl(self.url+'#manage'))
        self.wait_js("!!document.querySelector('[data-category=none]')")
        self.js("document.querySelector('[data-category=none]').click();document.querySelector('[data-tag-action=ai-organize]').click()")
        self.wait_js("document.querySelector('#tag-ai-profile')?.disabled===false")
        answer=json.dumps(dict(suggestions=[dict(id=tid,action='rename',name='合成样例(测试)',reason='区分同名样例')]))
        with patch.object(ai_api,'generate',return_value=answer):
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("!!document.querySelector('[data-org-row]')")
            self.assertEqual(self.db.get_tag(tid)['name'],'合成样例')
            with self.second_page() as other:
                other.wait_js("document.querySelector('#import').getAttribute('aria-disabled')==='true'")
                other.js("location.hash='#manage'")
                other.wait_js("document.querySelector('[data-tag-action=new-tag]')?.getAttribute('aria-disabled')==='true'")
                other.pointer_click('[data-tag-action=new-tag]')
                other.wait_js("document.querySelector('.action-feedback')?.textContent.includes('标签整理')")
            resume_save = threading.Event()
            post = self.service.post
            def delay_save(route, body):
                if route == '/api/tags/apply-review':
                    resume_save.wait(12)
                return post(route, body)
            with patch.object(self.service, 'post', side_effect=delay_save):
                try:
                    self.js("document.querySelector('[data-org-row]').click();document.querySelector('#org-save').click();location.hash='#library'")
                    self.wait_js("document.body.dataset.page==='library' && !document.querySelector('#review-link').hidden && document.querySelector('#org-save')?.disabled")
                    self.assertEqual(self.db.get_tag(tid)['name'],'合成样例')
                finally:
                    resume_save.set()
                self.wait_js("document.querySelector('#review-link').hidden")
            self.wait_js("document.querySelector('.action-feedback')?.textContent.includes('已保存 1 条建议') && document.querySelector('#review-link').hidden")
            self.assertTrue(self.js("return location.hash==='#library' && !document.querySelector('#import').hasAttribute('data-review-locked')"))
            self.js("location.hash='#manage'")
            self.wait_js(f"document.querySelector('[data-edit-tag=\"{tid}\"]')?.textContent.includes('合成样例(测试)')",timeout=12)

    def test_disabled_action_explains_selection_and_page_boundary(self):
        self.js("location.hash='#manage'")
        self.wait_js("!!document.querySelector('[data-tag-action=aliases]')")
        self.pointer_click('[data-tag-action=aliases]')
        self.wait_js("document.querySelector('.action-feedback')?.textContent.includes('已选 0')")
        self.js("const boxes=document.querySelectorAll('[data-select-tag]');boxes[0].click();document.querySelectorAll('[data-select-tag]')[1].click()")
        self.pointer_click('[data-tag-action=aliases]')
        self.wait_js("document.querySelector('.action-feedback')?.textContent.includes('已选 2')")
        self.assertFalse(self.js("return document.querySelector('#modal').open"))
        self.js("document.querySelector('[data-tag-action=page][data-page-step=\"-1\"]').scrollIntoView()")
        self.pointer_click('[data-tag-action=page][data-page-step="-1"]')
        self.wait_js("document.querySelector('.action-feedback')?.textContent.includes('第一页')")
        self.page.setUrl(QUrl(self.url+'guide.html#aiTagOrganize'))
        self.wait_js("!!document.querySelector('.roam-prev:disabled')")
        self.js("document.querySelector('.roam-prev').scrollIntoView({block:'center'})")
        self.pointer_click('.roam-prev')
        self.wait_js("document.querySelector('.action-feedback')?.textContent.includes('开头')")

    def test_tag_toolbar_labels_fit_at_different_widths(self):
        self.page.setUrl(QUrl(self.url+'#manage'))
        self.wait_js("!!document.querySelector('[data-tag-action=ai-organize]')")
        self.js(f"document.querySelector('[data-category=\"{self.category}\"]').click()")
        for width in (1680,980,390):
            self.view.resize(width,850)
            self.wait_js(f"innerWidth==={width}")
            labels=self.js("""
                const buttons=[...document.querySelectorAll('.taxonomy-table > .compact-toolbar [data-tag-action]:not([data-page])')];
                return buttons.filter(b=>{
                    const r=b.getBoundingClientRect(), box=b.closest('.compact-toolbar').getBoundingClientRect();
                    return b.textContent.endsWith('…') || b.scrollWidth>b.clientWidth+1 ||
                      r.left<Math.max(0,box.left)-1 || r.right>Math.min(innerWidth,box.right)+1;
                }).map(b=>b.textContent);
            """)
            self.assertEqual(labels,[],width)
        self.page.setUrl(QUrl(self.url+'#settings'))
        restore="document.querySelector('[data-action=config-import]')"
        self.wait_js(f"{restore}?.textContent==='从配置包恢复'")
        self.assertTrue(self.js(f"const b={restore},r=b.getBoundingClientRect();return r.width>0&&r.left>=0&&r.right<=innerWidth&&b.scrollWidth<=b.clientWidth+1"))
        self.js("location.hash='#library'")
        self.wait_js(f"!document.querySelector('#library-view').hidden && !!document.querySelector('[data-open=\"{self.single}\"]')")
        self.js(f"document.querySelector('[data-open=\"{self.single}\"]').click()")
        remove="document.querySelector('#detail[open] [data-action=remove-detail]')"
        self.wait_js(f"{remove}?.textContent==='移除'")
        self.assertTrue(self.js(f"const b={remove},r=b.getBoundingClientRect();return r.width>0&&r.left>=0&&r.right<=innerWidth&&b.scrollWidth<=b.clientWidth+1"))

    def test_ai_import_classifies_current_draft_tags_on_accept_all(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="vision"))
        self.stage_import_choice(True,source_tags=["燕子","鸽子"])
        self.js("document.querySelector('#editor-ai-tool > summary').click()")
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        reply=dict(suggestions=[dict(action='add',name='鸽子',category='鸟类',reason='属于鸟类')],
                   classifications=[dict(names=['燕子'],category='鸟类',reason='属于鸟类')])
        with patch.object(ai_api,'generate',return_value=json.dumps(reply)) as model:
            self.js("document.querySelector('[data-ai-op=run]').click()")
            self.wait_js("document.querySelectorAll('.ai-proposal').length===2")
            data=json.loads(model.call_args.args[1].split("Input data:\n")[1])
            self.assertCountEqual([row[1:] for row in data['current']],[["燕子",""],["鸽子",""]])
            self.assertEqual(len({row[0] for row in data['current']}),2)
            self.assertNotIn('燕子',model.call_args.kwargs['prefix'])
            self.capture_editor_guide('draft-tags','MFM_DRAFT_TAG_GUIDE_DIR')
        self.js("document.querySelector('[data-proposal]').click()")
        self.js("document.querySelector('[data-ai-op=all]').click()")
        self.wait_js("document.querySelector('.ai-status').textContent.includes('已加入编辑草稿')")
        self.assertIsNone(self.db.find_tag("燕子",None))
        self.js("document.querySelector('#editor-save').click()")
        self.wait_js("document.querySelector('#modal-body').textContent.includes('燕子（鸟类）')")
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("!location.hash.startsWith('#edit')")
        for name in ('燕子','鸽子'):
            result=[t for t in self.db.list_tags_with_category() if t['name']==name]
            self.assertEqual([t['category_name'] for t in result],['鸟类'])
            self.addCleanup(self.db.delete_tag,result[0]['id'])

    def capture_rule_panel(self,directory,name,selector,bottom=None):
        QTest.qWait(650)
        if selector!="#modal":
            self.js(f"document.querySelector('{selector}').scrollIntoView({{block:'center',behavior:'instant'}})")
        self.view.grab()
        QTest.qWait(2000)
        x,y,w,h=self.js(f"""const r=document.querySelector('{selector}').getBoundingClientRect();
            const end=document.querySelector('{bottom or selector}').getBoundingClientRect().bottom;
            return [r.x-2,r.y-2,r.width+4,end-r.y+4].map(v=>Math.round(v*1.25))""")
        self.assertTrue(self.view.grab().copy(x,y,w,h).save(os.path.join(directory,name+'.webp'),'WEBP',95))

    def test_ai_rule_settings_preview_custom_mode_and_independent_format(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        self.addCleanup(self.service.ai_rules.path.unlink,missing_ok=True)
        pid=store.change(dict(name="示例连接",format="responses",base="https://example.test/v1",model="vision"))["id"]
        with patch.object(ai_api,"request",return_value={"data":[dict(id="vision",supported_reasoning_efforts=["low","high"])]}):
            self.service.ai_catalogs.read(store.resolve({"id":pid}),refresh=True)
        def click(s):
            self.js(f"document.querySelector({json.dumps(s)}).click()")
        def change(s,v,event="change"):
            self.js(f"const n=document.querySelector({json.dumps(s)});n.value={json.dumps(v)};n.dispatchEvent(new Event('{event}',{{bubbles:true}}))")
        def shot(step,selector):
            if directory:
                self.capture_rule_panel(directory,f'aiRules-{step}',selector)
        directory=os.environ.get("MFM_RULE_GUIDE_DIR")
        if directory:
            self.view.resize(1600,1450)
            self.view.setZoomFactor(1.25)
        self.page.setUrl(QUrl(self.url+'?rules#settings'))
        self.wait_js("document.querySelector('#ai-rule-new')?.disabled===false")
        shot(1,'#ai-rule-settings')
        click('#ai-rule-edit')
        self.assertIn('给作品打标',self.js("return document.querySelector('#ai-rule-text').value"))
        change('#ai-rule-text','只识别有依据的服饰','input')
        click('#modal-submit')
        self.wait_js("!document.querySelector('#modal').open && document.querySelector('#ai-rule-status').textContent.includes('已保存')")
        click('#ai-rule-edit')
        self.assertEqual(self.js("return document.querySelector('#ai-rule-text').value"),'只识别有依据的服饰')
        click('#modal-cancel')
        click('#ai-rule-reset')
        self.answer_dialog()
        self.wait_js("document.querySelector('#ai-rule-status').textContent.includes('已恢复默认')")
        click('#ai-rule-new')
        change('#ai-rule-name','服饰与配色','input')
        extra='优先区分服装款式、主色和配饰。看不清材质时不要猜测。'
        change('#ai-rule-text',extra,'input')
        change('#ai-rule-section','classify')
        self.assertIn("current",self.js("return document.querySelector('#ai-rule-text').value"))
        change('#ai-rule-section','common')
        self.assertEqual(self.js("return document.querySelector('#ai-rule-text').value"),extra)
        shot(2,'#modal')
        click('#ai-rule-compact')
        click('#ai-rule-preview')
        self.wait_js("document.querySelector('#ai-rule-output').textContent.includes('服装款式')")
        preview=self.js("return document.querySelector('#ai-rule-output').textContent")
        self.assertIn("不要用编号",preview)
        self.assertIn("不创建或使用 artist", preview)
        self.assertIn("英文名更常见", preview)
        self.assertIn("优先复用库内标签", preview)
        shot(3,'#modal')
        click('#modal-submit')
        self.wait_js("!document.querySelector('#modal').open && document.querySelector('#ai-rule-list').selectedOptions[0]?.text==='服饰与配色'")
        rid=self.js("return document.querySelector('#ai-rule-list').value")
        self.js(f"location.hash='#edit?ids={self.single}&tool=ai'")
        self.wait_js("!!document.querySelector('[data-ai-effort] option[value=high]')")
        change('[data-ai-rule]',rid)
        change('[data-ai-effort]','high')
        shot(4,'#editor-ai-tool')
        with patch.object(ai_api,"generate",return_value='{"suggestions":[]}') as send:
            for compact,level in ((True,'high'),(False,'high'),(False,'low')):
                if self.js("return document.querySelector('[data-ai-compact]').checked")!=compact:
                    click('[data-ai-compact]')
                change('[data-ai-effort]',level)
                click('[data-ai-op=run]')
                self.wait_js("document.querySelector('.ai-status').textContent.includes('完成 1 件')")
                self.assertEqual(send.call_args.args[0]['effort'],level)
                self.assertIn(extra,send.call_args.kwargs['prefix'])
                self.assertEqual('不要用编号' in send.call_args.kwargs['prefix'],not compact)
                if not compact:
                    self.assertEqual(send.call_args.kwargs['prefix'].split("\nLibrary data:")[0],preview)
            self.assertEqual(send.call_count,3)
        self.page.setUrl(QUrl(self.url+f'?rules-reopen#edit?ids={self.single}&tool=ai'))
        self.wait_js("location.search==='?rules-reopen' && document.querySelector('[data-ai-effort]')?.value==='low'")
        self.assertEqual(self.js("return document.querySelector('[data-ai-rule]').value"),rid)
        self.assertFalse(self.js("return document.querySelector('[data-ai-compact]').checked"))
        self.js("location.hash='#settings'")
        self.wait_js("document.querySelector('#ai-rule-list')?.disabled===false")
        change('#ai-rule-list',rid)
        click('#ai-rule-reset')
        self.answer_dialog()
        self.wait_js("document.querySelector('#ai-rule-status')?.textContent.includes('已删除模式')")
        self.assertNotIn(rid,self.service.ai_rules.read())
        self.page.setUrl(QUrl(self.url+f'?removed#edit?ids={self.single}&tool=ai'))
        self.wait_js("location.search==='?removed' && document.querySelector('[data-ai-rule]')?.value==='economy'")
        self.assertEqual(self.js("return document.querySelector('[data-ai-effort]').value"),'low')
        self.assertFalse(self.js("return document.querySelector('[data-ai-compact]').checked"))
        self.js("""const key=Object.keys(localStorage).find(k=>k.startsWith('mfm-ai-use-')&&k.endsWith('-rule')).slice(0,-5);
            localStorage.removeItem(key+'-rule');localStorage.removeItem(key+'-format');localStorage.setItem(key,'accurate')""")
        self.page.setUrl(QUrl(self.url+f'?legacy#edit?ids={self.single}&tool=ai'))
        self.wait_js("location.search==='?legacy' && document.querySelector('[data-ai-rule]')?.value==='accurate'")
        self.assertEqual(self.js("return document.querySelector('[data-ai-effort]').value"),'auto_high')
        self.assertTrue(self.js("return document.querySelector('[data-ai-compact]').checked"))

    def test_ai_classification_presets_review_reuse_and_save(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="分类示例",format="responses",base="https://example.test/v1",model="vision"))
        names=["燕子","海鸥","天鹅","鸽子"]
        self.addCleanup(self.db.set_alias,self.single,self.db.get_media(self.single)["alias"] or "")
        self.db.set_alias(self.single,"湖边的鸟群")
        if not any(r["name"]=="鸟类" for r in self.db.list_categories()):
            self.addCleanup(self.db.delete_category,self.db.add_category("鸟类"))
        category=self.db.get_or_create_category("鸟类")
        tids=[self.db.get_or_create_tag(n) for n in names]
        for tid in tids:
            self.addCleanup(self.db.delete_tag,tid)
        self.db.add_tags_to_medias([self.single],tids[:3])
        self.db.add_tags_to_medias([self.members[0]],tids)
        if os.environ.get('MFM_CLASSIFY_GUIDE_DIR'):
            self.view.resize(1920,1900)
            self.view.setZoomFactor(1.5)
        self.page.setUrl(QUrl(f"{self.url}?fixture=classify#edit?ids={self.single}&tool=ai"))
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        def click(s):
            self.js(f"document.querySelector({json.dumps(s)}).click()")
        def capture(index):
            if directory:=os.environ.get('MFM_CLASSIFY_GUIDE_DIR'):
                self.wait_js("innerWidth===1280")
                QTest.qWait(350)
                self.js("document.querySelector('#ai-editor').scrollTop=0")
                QTest.qWait(450)
                x,y,w,h=self.js("""const r=document.querySelector('#editor-ai-tool').getBoundingClientRect();
                    const bottom=document.querySelector('.ai-proposal-actions')||document.querySelector('[data-ai-op=run]');
                    return [r.x-2,r.y-2,r.width+4,bottom.getBoundingClientRect().bottom+14-r.y].map(v=>Math.round(v*1.5))""")
                self.assertTrue(self.view.grab().copy(x,y,w,h).save(os.path.join(directory,f'aiClassification-{index}.webp'),'WEBP',95))
        def predict(profile,prompt,jpeg,**kw):
            if jpeg:
                return json.dumps(dict(suggestions=[["add","鸽子","鸟类","画面中有鸽子"]]))
            current=json.loads(prompt.split("Input data:\n")[1])["current"]
            ids={name:i for i,name in current}
            if len(current)==1:
                self.assertEqual(list(ids),["海鸥"])
                return json.dumps(dict(classifications=[["鸟类",[1],"常见海鸟"]]))
            return json.dumps(dict(classifications=[["鸟类",[ids["燕子"]],"燕科鸟类"]],uncertain=[ids["天鹅"]]))
        self.assertEqual(self.js("return [...document.querySelector('[data-ai-rule]').options].slice(0,3).map(n=>n.text)"),
                         ["常规打标","均衡","高准确性"])
        self.assertTrue(self.js("return document.querySelector('[data-ai-compact]').checked"))
        capture(1)
        with patch.object(ai_api,"generate",side_effect=predict) as model:
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('.ai-usage')?.textContent.includes('成功请求 3 次')")
            self.assertIn("依据不足 1 项",self.js("return document.querySelector('.ai-status').textContent"))
            self.assertEqual(self.js("return document.querySelectorAll('.ai-proposal').length"),4)
            self.js("[...document.querySelectorAll('.ai-proposal')].find(n=>n.textContent.includes('调分类 鸽子')).click()")
            self.assertIn("影响所有",self.js("return document.querySelector('.ai-pick-detail').textContent"))
            capture(2)
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('.ai-usage')?.textContent.includes('本地复用 1 件')")
            self.assertIn("天鹅",self.js("return document.querySelector('.ai-status').textContent"))
            self.assertEqual(model.call_count,3)
        click('[data-ai-op=all]')
        self.wait_js("document.querySelector('.ai-status').textContent.includes('已加入编辑草稿')")
        self.assertIsNone(self.db.get_tag(tids[-1])["category_id"])
        self.assertNotIn(tids[-1],self.db.get_tag_ids_for_media(self.single))
        click('#editor-save')
        self.wait_js("document.querySelector('#modal-body').textContent.includes('全库标签分类：鸽子')")
        click('#modal-submit')
        self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('#modal').open")
        self.assertEqual([self.db.get_tag(t)["category_id"] for t in tids],[category,category,None,category])
        self.assertIn(tids[-1],self.db.get_tag_ids_for_media(self.single))

    def test_ai_shared_category_conflict_blocks_accept_all_before_draft_changes(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="分类冲突测试",format="responses",base="https://example.test/v1",model="text"))
        tid=self.db.get_or_create_tag("杜鹃")
        self.addCleanup(self.db.delete_tag,tid)
        self.db.add_tags_to_medias(self.members[:2],[tid])
        self.page.setUrl(QUrl(f"{self.url}?fixture=conflict#batch-ai?ids={self.gid}"))
        self.wait_js("document.querySelectorAll('[data-batch-work]').length===30 && document.querySelector('[data-ai-op=run]')?.disabled===false")
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        for attr,value in (("mode","tags_only"),("scope","selected")):
            self.js(f"const s=document.querySelector('[data-ai-{attr}]');s.value='{value}';s.dispatchEvent(new Event('change',{{bubbles:true}}))")
        for mid in self.members[:2]:
            click(f'[data-ai-work="{mid}"]')
        answers=[json.dumps(dict(classifications=[[category,[1],"上下文中的名称"]])) for category in ("鸟类","花卉")]
        with patch.object(ai_api,"generate",side_effect=answers):
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('.ai-status').textContent.includes('完成 2 件')")
        click('[data-ai-op=all]')
        self.wait_js("document.querySelector('.ai-status').textContent.includes('不同的分类建议')")
        self.assertIn("待审核 · 2 条", self.js("return document.querySelector('.ai-review-head').textContent"))
        self.assertIsNone(self.db.get_tag(tid)["category_id"])

    def test_ai_tags_only_in_import_editor(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="标签整理示例",format="responses",base="http://localhost:11434/v1",model="text"))
        category=self.db.add_category("外观")
        self.addCleanup(self.db.delete_category,category)
        self.stage_import_choice(True,source_tags=["red_hair","blue_eyes"])
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        def select_mode(mode):
            self.js(f"const s=document.querySelector('[data-ai-mode]');s.value='{mode}';s.dispatchEvent(new Event('change',{{bubbles:true}}))")
        def screenshot(step,selector):
            if directory:=os.environ.get('MFM_TAG_CLASSIFICATION_GUIDE_DIR'):
                self.view.resize(1600,1650)
                self.view.setZoomFactor(1.25)
                self.wait_js("innerWidth===1280")
                self.js("document.querySelector('#ai-editor').scrollTop=0")
                self.capture_rule_panel(directory,f'tagClassification-{step}','#editor-ai-tool',selector)
        click('#editor-ai-tool > summary')
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        self.assertEqual(self.js("return document.querySelector('[data-ai-mode]').value"),"media")
        select_mode("tags_only")
        for field,value in (('alias','采集标签示例'),('description','人物外观设定')):
            self.js(f"const n=document.querySelector('[data-field={field}]');n.value='{value}';n.dispatchEvent(new Event('input',{{bubbles:true}}))")
        screenshot(1,'[data-ai-op=run]')
        answer=dict(classifications=[dict(names=['red_hair','blue_eyes'],category='外观',reason='两个标签分别描述发色和瞳色。')])
        with patch.object(ai_api,'generate',return_value=json.dumps(answer)) as model:
            click('[data-ai-op=run]')
            self.wait_js("document.querySelectorAll('.ai-proposal').length===2")
            self.assertIsNone(model.call_args.args[2])
            data=json.loads(model.call_args.args[1].split("Input data:\n")[1])
            self.assertEqual((data['title'],data['description']),('采集标签示例','人物外观设定'))
        click('.ai-proposal')
        screenshot(2,'.ai-proposal-actions')
        select_mode("media")
        self.assertFalse(self.js("return !!document.querySelector('.ai-proposal')"))
        select_mode("tags_only")
        self.assertEqual(self.js("return document.querySelectorAll('.ai-proposal').length"),2)
        click('[data-ai-op=all]')
        self.wait_js("document.querySelector('.ai-status').textContent.includes('已加入编辑草稿')")
        self.assertIsNone(self.db.find_tag("red_hair",category))
        click('#editor-save')
        self.wait_js("document.querySelector('#modal-body').textContent.includes('red_hair（外观）')")
        click('#modal-submit')
        self.wait_js("document.body.dataset.page==='library'")
        for name in ("red_hair","blue_eyes"):
            tag=self.db.find_tag(name,category)
            self.assertIsNotNone(tag)
            self.addCleanup(self.db.delete_tag,tag["id"])

    def test_ai_editor_duplicate_removal_only_changes_the_reviewed_work(self):
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        store.change(dict(name="演示连接", format="responses", base="http://localhost:11434/v1", model="vision"))
        self.addCleanup(self.db.set_alias, self.single, self.db.get_media(self.single)["alias"] or "")
        self.db.set_alias(self.single, "骑行标签示例")
        category = self.db.add_category("交通工具")
        self.addCleanup(self.db.delete_category, category)
        retained, duplicate, specific = [self.db.get_or_create_tag(n, category) for n in ("自行车","bicycle","山地自行车")]
        for tid in (retained, duplicate, specific):
            self.addCleanup(self.db.delete_tag, tid)
        self.db.add_tags_to_medias([self.single, self.members[0]], [retained, duplicate, specific])
        self.page.setUrl(QUrl(f"{self.url}?fixture=duplicates#edit?ids={self.single}&tool=ai"))
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        reply = dict(suggestions=[dict(action="remove", name="bicycle", target="自行车", reason="两者是中英文写法")])
        with patch.object(ai_api, "generate", return_value=json.dumps(reply)) as model:
            click('[data-ai-op=run]')
            self.wait_js("document.querySelector('.ai-proposal')?.textContent.includes('移除 bicycle')")
            rules = model.call_args.kwargs["prefix"]
            work = json.loads(model.call_args.args[1].split("Input data:\n")[1])
            words = {i:name for i,name,_ in json.loads(rules.split("Library data:\n")[1])["tags"] + work["extra"]}
            self.assertTrue({"自行车","bicycle","山地自行车"} <= {words[i] for i in work["current"]})
            self.assertIn('["remove",7,2,"中英同义"]', rules)
        click('.ai-proposal')
        self.assertIn('本件保留「自行车」', self.js("return document.querySelector('.ai-pick-detail').textContent"))
        if directory := os.environ.get('MFM_DUPLICATE_GUIDE_DIR'):
            self.view.resize(1600, 960)
            self.view.setZoomFactor(1.25)
            self.wait_js("innerWidth===1280")
            self.js("document.querySelector('.ai-proposal-actions').scrollIntoView({block:'nearest'})")
            QTest.qWait(150)
            x,y,w,h = self.js("""const r=document.querySelector('#editor-ai-tool').getBoundingClientRect();
                const bottom=document.querySelector('.ai-proposal-actions').getBoundingClientRect().bottom;
                return [r.x-4,r.y-4,r.width+8,bottom-r.y+12].map(v=>Math.round(v*1.25))""")
            self.assertTrue(self.view.grab().copy(x,y,w,h).save(os.path.join(directory,'aiTaxonomy-6.webp'),'WEBP',95))
        click(f'#editor-current-tags [data-pick-tag=t{retained}]')
        click('[data-ai-op=accept]')
        self.wait_js("document.querySelector('.ai-status').textContent.includes('准备保留的标签已从本件作品移除')")
        self.assertTrue(self.js(f"return !!document.querySelector('#editor-current-tags [data-pick-tag=t{duplicate}]')"))
        self.editor_tag_search('自行车')
        click(f'#editor-tags [data-pick-tag=t{retained}]')
        click('[data-ai-op=accept]')
        self.wait_js(f"!document.querySelector('#editor-current-tags [data-pick-tag=t{duplicate}]')")
        self.assertIn(duplicate, self.db.get_tag_ids_for_media(self.single))
        click('#editor-save')
        self.wait_js("document.querySelector('#modal').open")
        click('#modal-submit')
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertNotIn(duplicate, self.db.get_tag_ids_for_media(self.single))
        self.assertTrue({retained,specific} <= set(self.db.get_tag_ids_for_media(self.single)))
        self.assertTrue({retained,duplicate,specific} <= set(self.db.get_tag_ids_for_media(self.members[0])))

    def test_ai_editor_reviews_character_series_and_both_display_reasons(self):
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        store.change(dict(name="演示连接", format="responses", base="http://localhost:11434/v1", model="vision"))
        self.addCleanup(self.db.set_alias, self.single, self.db.get_media(self.single)["alias"] or "")
        self.db.set_alias(self.single, "博丽灵梦（东方红魔乡）同人，含明显性暗示和血腥画面")
        series = "东方project"
        categories = {r["name"]: r["id"] for r in self.db.list_categories()}
        for name in ("所属作品", "元信息"):
            if name not in categories:
                categories[name] = self.db.add_category(name)
                self.addCleanup(self.db.delete_category, categories[name])
        series_id = self.db.get_or_create_tag(series, categories["所属作品"])
        self.addCleanup(self.db.delete_tag, series_id)
        # Load the catalog after seeding the series in the temporary database.
        self.page.setUrl(QUrl(f"{self.url}?fixture=series#edit?ids={self.single}&tool=ai"))
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        reply = dict(suggestions=[dict(action="add", name=series, category="copyright",
                                       reason="标题注明博丽灵梦出自《东方红魔乡》，所属系列为东方project。")],
                     public_display=dict(because_dirty="标题提示有明显性暗示。", because_other="标题提示有血腥画面。"))
        with patch.object(ai_api, "generate", return_value=json.dumps(reply)) as model:
            self.js("document.querySelector('[data-ai-op=run]').click()")
            self.wait_js("document.querySelectorAll('[data-proposal]').length===3")
            model.assert_called_once()
            prompt = model.call_args.args[1]
            rules = model.call_args.kwargs["prefix"]
            source = prompt.split("Input data:\n")[1]
            self.assertIn("《宝可梦朱紫》", rules)
            metadata = json.loads(source)
            self.assertIn("东方红魔乡", metadata["title"])
            entries=json.loads(rules.split("Library data:\n")[1])["tags"] + metadata["extra"]
            self.assertIn([series,"所属作品"],[entry[1:] for entry in entries])
            self.capture_editor_guide('series-display', 'MFM_SERIES_GUIDE_DIR')
        for index, evidence in enumerate(("博丽灵梦", "明显性暗示", "血腥")):
            self.js(f"document.querySelector('[data-proposal=\"{index}\"]').click()")
            self.assertIn(evidence, self.js("return document.querySelector('.ai-pick-detail').textContent"))
        self.js("document.querySelector('[data-ai-op=all]').click()")
        self.wait_js("document.querySelector('.ai-status').textContent.includes('已加入编辑草稿')")
        self.assertNotIn(series_id, self.db.get_tag_ids_for_media(self.single))
        self.js("document.querySelector('#editor-save').click()")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("!location.hash.startsWith('#edit')")
        tags = {r["name"]: r for r in self.db.get_tags_for_media(self.single)}
        self.assertEqual(tags[series]["id"], series_id)
        for name in ("nsfw_(because_dirty)", "nsfw_(because_other)"):
            self.addCleanup(self.db.delete_tag, tags[name]["id"])
            self.assertEqual(tags[name]["category_name"], "元信息")

    def test_ai_settings_and_review_workflow(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        if directory:=os.environ.get('MFM_RULE_GUIDE_DIR'):
            self.view.resize(1800,1830)
            self.view.setZoomFactor(1.25)
        self.js("location.hash='#settings'")
        self.wait_js("document.querySelector('#ai-settings fieldset')?.disabled===false")
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        self.assertEqual(self.js("return [...document.querySelector('#ai-format').options].map(o=>o.value)"),
                         ['responses','anthropic','gemini','ollama'])
        self.assertEqual(self.js("return document.querySelector('#ai-test-state').dataset.state"), 'untested')
        self.js("document.querySelector('#ai-name').value='本机视觉服务';document.querySelector('#ai-base').value='http://localhost:11434/v1'")
        self.assertEqual(self.js("return document.querySelector('#ai-model').tagName"),'SELECT')
        with patch('src.web.ai_api.models',return_value=['vision-demo','vision-alt']) as catalog, patch('src.web.ai_api.generate', return_value='blue') as test_model:
            click('[data-ai=test]')
            self.wait_js("document.querySelector('#ai-settings [role=status]').textContent.includes('已测试 2 个模型')")
            catalog.assert_called_once()
            self.assertEqual(self.js("return [...document.querySelector('#ai-model').options].map(o=>o.value)"),['vision-demo','vision-alt'])
            self.assertCountEqual([call.args[0]['model'] for call in test_model.call_args_list],['vision-demo','vision-alt'])
            self.assertTrue(test_model.call_args.args[2].startswith(b'\xff\xd8'))
        click('[data-ai=save]')
        self.wait_js("document.querySelector('#ai-settings [role=status]').textContent==='连接已保存'")
        self.assertEqual(store.public()[0]['test_status'],'success')
        self.assertEqual(self.js("return document.querySelector('#ai-test-state').dataset.state"), 'success')
        store.change(dict(name='备用视觉服务',format='gemini',base='https://generativelanguage.googleapis.com/v1beta',model='vision-two'))
        self.js("location.hash='#manage'")
        self.wait_js("!!document.querySelector('[data-tag-action=ai-media]')")
        click('[data-tag-action=ai-media]')
        self.wait_js(f"!!document.querySelector('#ai-matches [data-mid=\"{self.single}\"]')")
        click(f'#ai-matches [data-mid="{self.single}"]')
        self.wait_js("document.querySelectorAll('#ai-editor [data-profile]').length>=2")
        self.assertTrue(self.js("return document.querySelector('.editor-tools #editor-ai-tool').open && !document.querySelector('.editor-tools .editor-bulk')"))
        click('.ai-picker summary')
        if directory:
            self.capture_rule_panel(directory,'aiTagging-3','#editor-ai-tool')
        with patch.object(ai_api,'request',return_value={'models':[{'name':'vision-two'},{'name':'vision-three','supportedThinkingLevels':['LOW','HIGH']},{'name':'v' * 150}]}):
            self.js("document.querySelectorAll('#ai-editor [data-model-load]')[1].click()")
            self.wait_js("!!document.querySelector('[data-model=\"vision-three\"]')")
            self.assertTrue(self.js("""const panel=document.querySelector('#ai-editor'), list=document.querySelector('#editor-item-list');
                return panel.scrollWidth<=panel.clientWidth+1 && Math.abs(panel.getBoundingClientRect().right-list.getBoundingClientRect().right)<=1;"""))
        click('[data-model="vision-three"]')
        self.wait_js("!!document.querySelector('[data-ai-effort] option[value=high]')")
        self.assertEqual(self.js("return document.querySelector('[data-ai-effort]').value"),"auto_low")
        self.js("const s=document.querySelector('[data-ai-effort]');s.value='high';s.dispatchEvent(new Event('change',{bubbles:true}))")
        click('.ai-picker summary')
        click('[data-model="vision-two"]')
        self.wait_js("!document.querySelector('[data-ai-op=run]').disabled && document.querySelector('[data-ai-effort]').options.length===4")
        self.js("const s=document.querySelector('[data-ai-effort]');s.value='';s.dispatchEvent(new Event('change',{bubbles:true}))")
        click('.ai-picker summary')
        click('[data-model="vision-three"]')
        self.wait_js("document.querySelector('[data-ai-effort]')?.value==='high' && !document.querySelector('[data-ai-op=run]').disabled")
        if directory:
            self.capture_rule_panel(directory,'aiTagging-4','#editor-ai-tool')
        self.page.setUrl(QUrl(self.url+f'?remember-model#edit?ids={self.single}'))
        self.wait_js("location.search==='?remember-model' && document.querySelector('.ai-picker summary')?.textContent.includes('vision-three') && document.querySelector('[data-ai-effort]')?.value==='high'")
        click('#editor-ai-tool > summary')
        self.assertEqual(store.public()[1]['model'],'vision-two')
        tag='blue_background'
        initial_categories={r['id'] for r in self.db.list_categories()}
        before=self.db.annotation_snapshot([self.single])
        self.addCleanup(self.db.restore_annotations,before)
        with patch('src.web.ai_api.suggest',return_value=[dict(action='add',name=tag,category='general',reason='画面为蓝色。',target='')]) as suggest:
            click('[data-ai-op=run]')
            self.wait_js("!!document.querySelector('.ai-proposal')")
            self.assertEqual(suggest.call_args.args[0]['model'],'vision-three')
            self.assertEqual(suggest.call_args.args[0]['format'],'gemini')
            self.assertEqual(suggest.call_args.args[0]['effort'],'high')
            self.assertTrue(suggest.call_args.args[2].startswith(b'\xff\xd8'))
            self.assertNotIn(tag,[r['name'] for r in self.db.list_tags()])
            def guide_reply(profile, *_, **options):
                if profile['model']=='vision-denied' or profile['base'].endswith('/denied'):
                    raise ai_api.AIConnectionError('API 返回 HTTP 403，请检查服务地址、密钥、模型权限和额度')
                return '蓝色'
            def guide_catalog(profile, *, controls=None):
                if controls is not None:
                    controls['vision-demo']=('effort',['low','medium','high'])
                return ['vision-demo','vision-denied']
            with patch('src.web.ai_api.generate', side_effect=guide_reply), patch('src.web.ai_api.models',side_effect=guide_catalog):
                guide_tags=['blue_background','simple_background','no_humans','monochrome']
                with patch('src.web.ai_api.suggest',return_value=[dict(action='add',name=n,category='general',reason='根据预览画面提出。',target='') for n in guide_tags]):
                    self.capture_editor_guide()
                    self.capture_editor_guide('connections','MFM_CONNECTION_GUIDE_DIR')
            click('.ai-proposal')
            click('[data-ai-op=edit]')
            self.js("const i=document.querySelector('[data-edit=name]');i.value='reviewed_sky';i.dispatchEvent(new Event('input',{bubbles:true}))")
            click('#modal-submit')
            self.wait_js("!document.querySelector('#modal').open && document.querySelector('.ai-proposal.selected').textContent==='reviewed_sky'")
            click('[data-ai-op=accept]')
            self.wait_js("document.querySelector('#editor-current-tags').textContent.includes('reviewed_sky')")
            self.assertNotIn('reviewed_sky',[r['name'] for r in self.db.list_tags()])
            click('#editor-save')
            self.wait_js("document.querySelector('#modal').open")
            click('#modal-submit')
            self.wait_js("!location.hash.startsWith('#edit')")
            saved=next(r for r in self.db.list_tags() if r['name']=='reviewed_sky')
            if saved['category_id'] not in initial_categories:
                self.addCleanup(self.db.delete_category,saved['category_id'])
            self.addCleanup(self.db.delete_tag,saved['id'])
            self.assertIn(saved['id'],self.db.get_tag_ids_for_media(self.single))

    def test_ai_review_modifier_selection_and_batch_actions(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name='测试',format='responses',base='http://localhost:11434/v1',model='vision'))
        self.js(f"location.hash='#edit?ids={self.single}&tool=ai'")
        self.wait_js("document.querySelector('#editor-ai-tool')?.open && document.querySelector('[data-ai-op=run]')?.disabled===false")
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        def pick(index, modifiers=Qt.KeyboardModifier.NoModifier):
            selector=f'[data-proposal="{index}"]'
            self.js(f"""const chip=document.querySelector({json.dumps(selector)});
                chip.scrollIntoView({{block:'center',behavior:'instant'}});
                window.pickReady=false;
                requestAnimationFrame(()=>requestAnimationFrame(()=>window.pickReady=true));""")
            self.wait_js(f"""window.pickReady && (()=>{{
                const chip=document.querySelector({json.dumps(selector)}),r=chip.getBoundingClientRect();
                return chip.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
            }})()""")
            self.pointer_click(selector,modifiers)
        def selected(*indices):
            self.wait_js("Array.from(document.querySelectorAll('.ai-proposal.selected[aria-pressed=true]'),n=>n.dataset.proposal).join() === "
                         + json.dumps(','.join(map(str,indices))))
        tags=['Tag 000','review_one','review_two','review_three','review_four']
        with patch.object(ai_api,'suggest',return_value=[dict(action='add',name=n,category='general',reason='测试原因',target='') for n in tags]):
            click('[data-ai-op=run]')
            self.wait_js("document.querySelectorAll('.ai-proposal').length===5")
        self.assertTrue(self.js("return document.querySelector('[data-ai-op=accept]').disabled"))
        self.assertTrue(self.js(f"""const a=document.querySelector('.ai-proposal'), b=document.querySelector('[data-pick-tag="t{self.tags[0]}"]');
            return a.dataset.categoryName===b.dataset.categoryName && getComputedStyle(a).backgroundColor===getComputedStyle(b).backgroundColor;"""))
        ctrl,shift=Qt.KeyboardModifier.ControlModifier,Qt.KeyboardModifier.ShiftModifier
        pick(1); selected(1)
        pick(4,ctrl); selected(1,4)
        pick(4,ctrl); selected(1)
        pick(3,ctrl); selected(1,3)
        pick(0,shift); selected(0,1,2,3)
        pick(2,shift); selected(2,3)
        pick(4,ctrl|shift); selected(2,3,4)
        QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_A,ctrl); selected(0,1,2,3,4)
        QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_Escape); selected()
        pick(1); pick(3,ctrl); selected(1,3)
        click('[data-ai-op=edit]')
        self.wait_js("document.querySelectorAll('.ai-edit-suggestion').length===2")
        self.js("document.querySelector('[data-edit=name]').value='discarded_name'")
        click('#modal-cancel')
        selected(1,3)
        click('[data-ai-op=edit]')
        self.assertEqual(self.js("return document.querySelector('[data-edit=name]').value"),'review_one')
        self.js("const fields=document.querySelectorAll('[data-edit=name]');fields[0].value='edited_one';fields[1].value=' '")
        click('#modal-submit')
        self.wait_js("document.querySelector('#modal').open && document.querySelector('#modal-error').textContent")
        self.js("document.querySelectorAll('[data-edit=name]')[1].value='edited_three'")
        click('#modal-submit')
        self.wait_js("!document.querySelector('#modal').open && document.querySelectorAll('.ai-proposal.selected')[1].textContent==='edited_three'")
        self.assertNotIn('edited_one',self.js("return document.querySelector('#editor-current-tags').textContent"))
        pick(0); selected(0)
        pick(4,ctrl); selected(0,4)
        click('[data-ai-op=reject]')
        self.wait_js("document.querySelectorAll('.ai-proposal').length===3 && document.querySelector('[data-ai-op=accept]').disabled")
        pick(0); selected(0)
        pick(2,ctrl); selected(0,2)
        click('[data-ai-op=edit]')
        self.js("document.querySelectorAll('[data-edit=name]')[1].value='-invalid_tag'")
        click('#modal-submit')
        click('[data-ai-op=accept]')
        self.wait_js("document.querySelector('.ai-status').textContent.includes('已接受 1 项') && document.querySelectorAll('.ai-proposal').length===2")
        selected(1)
        click('[data-ai-op=edit]')
        self.js("document.querySelector('[data-edit=name]').value='edited_three'")
        click('#modal-submit')
        click('[data-ai-op=accept]')
        self.wait_js("document.querySelectorAll('.ai-proposal').length===1 && document.querySelector('.ai-proposal').textContent==='review_two'")
        draft=self.js("return document.querySelector('#editor-current-tags').textContent")
        self.assertIn('edited_one',draft)
        self.assertIn('edited_three',draft)
        self.assertNotIn('review_four',draft)
        self.assertNotIn('edited_one',[r['name'] for r in self.db.list_tags()])
        records=map(json.loads,self.service.diagnostics.snapshot()['text'].splitlines())
        self.assertTrue(any(e['event']=='ai.review_failed' and e['count']==1 for e in records))

    def test_ai_taxonomy_colors_alias_directions_and_category_review(self):
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="演示连接",format="responses",base="http://localhost:11434/v1",model="vision"))
        birds=self.db.save_web_category("鸟类",color="#8dc9ac")
        places=self.db.save_web_category("地点",color="#ecc786")
        for cid in (birds,places):
            self.addCleanup(self.db.delete_category,cid)
        gull=self.db.save_web_tag("海鸥",category_name="鸟类",aliases=["海猫"])
        coast=self.db.save_web_tag("海岸",category_name="地点")
        tern=self.db.save_web_tag("燕鸥",category_name="地点")
        for tid in (gull,coast,tern):
            self.addCleanup(self.db.delete_tag,tid)
        self.db.add_tags_to_medias([self.members[0]],[gull,coast,tern])
        self.db.add_tags_to_medias([self.single],[tern])
        rows=[dict(action="add",name="seagull",category="鸟类",reason="海鸥的英文名称。"),
              dict(action="add",name="coast",category="地点",reason="画面中有海岸。"),
              dict(action="move",name="燕鸥",category="鸟类",reason="燕鸥和海鸥同属鸟类，按物种整理更易查找。")]
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        def edit_direction(index,action,query):
            click(f'[data-proposal="{index}"]')
            click('[data-ai-op=edit]')
            self.js(f"const s=document.querySelector('[data-edit=action]');s.value='{action}';s.dispatchEvent(new Event('change',{{bubbles:true}}))")
            click('[data-edit=target] + .select-control button')
            self.js(f"const s=document.querySelector('.select-popup input');s.value='{query}';s.dispatchEvent(new Event('input'))")
            click('.select-popup [role=option]')

        self.page.setUrl(QUrl(self.url+'?taxonomy#manage'))
        self.wait_js("!!document.querySelector('[data-tag-action=ai-media]')")
        click('[data-tag-action=ai-media]')
        self.wait_js(f"!!document.querySelector('#ai-matches [data-mid=\"{self.single}\"]')")
        click(f'#ai-matches [data-mid="{self.single}"]')
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        with patch.object(ai_api,"generate",return_value=json.dumps(dict(suggestions=rows))) as model:
            click('[data-ai-op=run]')
            self.wait_js("document.querySelectorAll('.ai-proposal').length===3")
            prefix = json.loads(model.call_args.kwargs["prefix"].split("Library data:\n")[1])
            work = json.loads(model.call_args.args[1].split("Input data:\n")[1])
            gull_row = next(row for row in prefix["tags"] + work["extra"] if row[1:] == ["燕鸥", "地点"])
            self.assertIn(gull_row[0], work["current"])
            self.capture_editor_guide('taxonomy','MFM_AI_TAXONOMY_GUIDE_DIR')
        self.assertEqual(self.js("return getComputedStyle(document.querySelector('.ai-proposal')).backgroundColor"),"rgb(141, 201, 172)")
        click('[data-proposal="2"]')
        self.assertIn("地点 → 鸟类",self.js("return document.querySelector('.ai-pick-detail').textContent"))
        click('[data-ai-op=edit]')
        self.js("document.querySelector('[data-edit=category]').value='取消的分类'")
        click('#modal-cancel')
        edit_direction(0,"alias","hm")
        click('#modal-submit')
        edit_direction(1,"primary","海岸")
        click('#modal-submit')
        click('[data-proposal="2"]')
        click('[data-ai-op=edit]')
        self.js("document.querySelector('[data-edit=category]').value='海鸟'")
        click('#modal-submit')
        click('[data-ai-op=all]')
        self.wait_js("document.querySelector('.ai-status').textContent.includes('已加入编辑草稿')")
        self.assertEqual(self.db.tag_editor_state(coast)['name'],'海岸')
        self.assertEqual(self.db.tag_editor_state(tern)['category_name'],'地点')
        self.assertNotIn('seagull',self.db.tag_editor_state(gull)['aliases'])
        click('#editor-save')
        self.wait_js("document.querySelector('#modal').open")
        for label in ('全库标签名称','海岸','coast','海鸟'):
            self.assertIn(label,self.js("return document.querySelector('#modal-body').textContent"))
        click('#modal-submit')
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertEqual(set(self.db.tag_editor_state(gull)['aliases']),{'海猫','seagull'})
        self.assertEqual(self.db.tag_editor_state(coast),dict(name="coast",aliases=["海岸"],category_name="地点"))
        self.assertEqual(set(self.db.get_tag_ids_for_media(self.single)),{gull,coast,tern})
        self.assertTrue({gull,coast,tern}<=set(self.db.get_tag_ids_for_media(self.members[0])))
        self.assertEqual(self.db.tag_editor_state(tern)['category_name'],'海鸟')
        self.addCleanup(self.db.delete_category,self.db.get_tag(tern)['category_id'])

    def test_ai_native_format_selection_catalog_and_image_test(self):
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        self.js("location.hash='#settings'")
        self.wait_js("document.querySelector('#ai-settings fieldset')?.disabled===false")
        select_format = "const f=document.querySelector('#ai-format');f.value=%s;f.dispatchEvent(new Event('change',{bubbles:true}))"
        status = "document.querySelector('#ai-settings [role=status]').textContent"
        cases = (
            ('anthropic', 'Anthropic', 'https://api.anthropic.com/v1', 'models', {'data':[{'id':'vision'}]},
             'messages', {'content':[{'type':'text','text':'blue'}]}),
            ('gemini', 'Google', 'https://generativelanguage.googleapis.com/v1beta', 'models', {'models':[{'name':'models/vision'}]},
             'models/vision:generateContent', {'candidates':[{'content':{'parts':[{'text':'blue'}]}}]}),
            ('ollama', 'Ollama', 'http://localhost:11434/api', 'tags', {'models':[{'name':'vision'}]},
             'chat', {'message':{'content':'blue'}}),
        )
        for fmt, name, base, catalog_path, catalog, image_path, reply in cases:
            with self.subTest(fmt=fmt), patch.object(ai_api,'request',side_effect=[catalog,reply]) as send:
                self.js("document.querySelector('#ai-new').click()")
                self.js(select_format % json.dumps(fmt))
                self.assertEqual(self.js("return [document.querySelector('#ai-base').value,document.querySelector('#ai-name').value]"),[base,name])
                self.js("document.querySelector('[data-ai=test]').click()")
                self.wait_js("document.querySelector('#ai-test-state').dataset.state==='success'")
                self.assertEqual([(c.args[0]['format'], c.args[1]) for c in send.call_args_list],
                                 [(fmt,catalog_path),(fmt,image_path)])
                self.js("document.querySelector('[data-ai=save]').click()")
                self.wait_js(status+"==='连接已保存'")
                self.assertEqual(store.public()[-1]['format'],fmt)
        self.js("const b=document.querySelector('#ai-base');b.value='https://gateway.example.test/v1';b.dispatchEvent(new Event('input'));document.querySelector('#ai-key').value='synthetic'")
        self.js(select_format % json.dumps('responses'))
        self.assertEqual(self.js("return [document.querySelector('#ai-base').value,document.querySelector('#ai-key').value,document.querySelector('#ai-test-state').dataset.state]"),
                         ['https://gateway.example.test/v1','','untested'])

    def test_ai_empty_catalog_and_switching_returned_models(self):
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        self.js("location.hash='#settings'")
        self.wait_js("document.querySelector('#ai-settings fieldset')?.disabled===false")
        with patch.object(ai_api,'request',return_value={'data':[]}):
            self.js("document.querySelector('[data-ai=save]').click()")
            self.wait_js("document.querySelector('#modal').open && document.querySelector('#modal-body').textContent.includes('没有可用模型')")
            self.assertFalse(store.public())
            self.js("document.querySelector('#modal-cancel').click()")
        def reply(profile, prompt, jpeg=None, **kwargs):
            if profile['model']=='denied':
                raise ai_api.AIConnectionError('HTTP 403',403)
            if profile['model']=='first' and jpeg:
                raise ai_api.AIConnectionError('不支持图片',400)
            return 'ok'
        with patch.object(ai_api,'models',return_value=['first','second','denied']) as catalog, patch.object(ai_api,'generate',side_effect=reply) as generate:
            self.js("document.querySelector('[data-ai=test]').click()")
            self.wait_js("document.querySelector('#ai-settings [role=status]').textContent.includes('图文通过 1，文字通过 1，失败 1')")
            self.assertCountEqual([call.args[0]['model'] for call in generate.call_args_list],['first','first','second','denied'])
            catalog.assert_called_once()
            self.assertEqual(self.js("return [...document.querySelector('#ai-model').options].map(o=>o.text)"),['first · 文字通过','second · 图文通过','denied · 测试失败'])
            self.js("document.querySelector('[data-ai=save]').click()")
            self.wait_js("document.querySelector('#ai-settings [role=status]').textContent==='连接已保存'")
            self.assertEqual(store.public()[0]['model'],'second')
            self.assertEqual(store.public()[0]['model_tests'],{'first':'text','second':'vision','denied':'failure'})
        with patch.object(ai_api,'models',return_value=['other','second']):
            self.js("document.querySelector('[data-ai=models]').click()")
            self.wait_js("document.querySelector('#ai-settings [role=status]').textContent.includes('已获取')")
            self.assertEqual(self.js("return document.querySelector('#ai-model').value"),'second')
        self.js("const k=document.querySelector('#ai-key');k.value='replacement';k.dispatchEvent(new Event('input'))")
        self.assertEqual(self.js("return [...document.querySelector('#ai-model').options].map(o=>o.value)"),[''])

    def test_ai_provider_default_name_and_manual_override(self):
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        self.js("location.hash='#settings'")
        self.wait_js("document.querySelector('#ai-settings fieldset')?.disabled===false")
        def fill(field, value):
            self.js(f"const el=document.querySelector('#ai-{field}');el.value={json.dumps(value)};el.dispatchEvent(new Event('input',{{bubbles:true}}))")
        name = "document.querySelector('#ai-name').value"
        self.assertEqual(self.js('return '+name), 'OpenAI')
        fill('base','https://')
        self.assertEqual(self.js('return '+name), '')
        fill('base','https://api.deepseek.com/v1')
        self.assertEqual(self.js('return '+name), 'DeepSeek')
        fill('name','视觉备用')
        fill('base','https://openrouter.ai/api/v1')
        self.assertEqual(self.js('return '+name), '视觉备用')
        with patch.object(ai_api,'models',return_value=['vision','art']) as catalog:
            self.js("document.querySelector('[data-ai=save]').click()")
            self.wait_js("document.querySelector('#ai-settings [role=status]').textContent==='连接已保存'")
            catalog.assert_called_once()
            self.assertEqual(store.public()[0]['model'],'vision')
            self.assertEqual(store.public()[0]['test_status'],'untested')
            self.assertEqual(self.js("return document.querySelector('#ai-model').options.length"),2)
        self.page.setUrl(QUrl(self.url+'?saved-name#settings'))
        self.wait_js("location.search==='?saved-name' && document.querySelector('#ai-profile')?.value && document.querySelector('#ai-name').value==='视觉备用'")
        fill('base','https://selfhost.example.test:8443/path')
        self.assertEqual(self.js('return '+name), '视觉备用')
        fill('name','')
        self.js("document.querySelector('#ai-name').focus();document.querySelector('#ai-base').focus()")
        self.assertEqual(self.js('return '+name), 'selfhost.example.test')
        fill('base','http://localhost:11434/v1')
        self.assertEqual(self.js('return '+name), 'Ollama')
        with patch.object(ai_api,'models',return_value=['local-vision']):
            self.js("document.querySelector('[data-ai=save]').click()")
            self.wait_js("document.querySelector('#ai-settings [role=status]').textContent==='连接已保存'")
        self.assertEqual(store.public()[0]['model'],'local-vision')
        self.assertEqual(store.public()[0]['name'], 'Ollama')
        self.js("document.querySelector('#ai-new').click()")
        self.assertEqual(self.js('return '+name), 'OpenAI')
        self.assertTrue(self.js("return document.querySelector('#ai-profile').parentElement.hidden && document.querySelector('[data-ai=delete]').hidden"))
        fill('name','第二项草稿')
        self.js("document.querySelector('#ai-manage').click()")
        self.assertEqual(self.js('return '+name), 'Ollama')
        self.assertFalse(self.js("return document.querySelector('#ai-profile').parentElement.hidden || document.querySelector('[data-ai=delete]').hidden"))
        self.js("document.querySelector('#ai-new').click()")
        self.assertEqual(self.js('return '+name), '第二项草稿')
        self.assertEqual(len(store.public()),1)

    def test_ai_failure_popup_and_status_per_connection(self):
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        legacy = dict(id='legacy',name='原有连接',format='chat',base='http://localhost:11434/v1',model='vision',key='')
        store.path.write_text(json.dumps([legacy]), encoding='utf-8')
        second = store.change(dict(name='第二个连接',base='http://localhost:11434/v1',model='model-b'))['id']
        self.js("location.hash='#settings'")
        self.wait_js("document.querySelector('#ai-profile')?.value==='legacy'")
        self.assertTrue(self.js("const s=document.querySelector('#ai-format');return s.value==='chat' && s.selectedOptions[0].disabled && !s.disabled"))
        state = "document.querySelector('#ai-test-state').dataset.state"
        failure = 'HTTP 403 <img src=x>，请检查模型权限'
        with patch.object(ai_api,'models',return_value=['vision','other']), patch.object(ai_api,'generate',side_effect=ai_api.AIConnectionError(failure)):
            self.js("document.querySelector('[data-ai=test]').click()")
            self.wait_js("document.querySelector('#modal').open")
            self.assertIn(failure,self.js("return document.querySelector('#modal-body').textContent"))
            self.assertIsNone(self.js("return document.querySelector('#modal-body img')"))
            self.js("document.querySelector('#modal-cancel').click()")
            self.assertEqual(self.js('return '+state),'failure')
        self.assertEqual(store.public()[0]['test_status'],'failure')
        def choose(profile):
            self.js(f"const s=document.querySelector('#ai-profile');s.value={json.dumps(profile)};s.dispatchEvent(new Event('change'))")
        choose(second)
        self.assertEqual(self.js('return '+state),'untested')
        choose('legacy')
        self.assertEqual(self.js('return '+state),'failure')
        for field in ('key','base'):
            self.js(f"const el=document.querySelector('#ai-{field}');el.value+='x';el.dispatchEvent(new Event('input'))")
            self.assertEqual(self.js('return '+state),'untested')
            choose('legacy')
        with patch.object(ai_api,'models',return_value=['vision','other']), patch.object(ai_api,'generate', return_value='blue') as generate:
            self.js("document.querySelector('[data-ai=test]').click()")
            self.wait_js(state+"==='success'")
            self.assertEqual(generate.call_args.args[0]['format'],'chat')
        self.page.setUrl(QUrl(self.url+'?reopen#settings'))
        self.wait_js("location.search==='?reopen' && document.querySelector('#ai-profile')?.value==='legacy' && document.querySelector('#ai-test-state')?.dataset.state==='success'")
        self.js("const n=document.querySelector('#ai-name');n.value='改名';n.dispatchEvent(new Event('input'));document.querySelector('[data-ai=save]').click()")
        self.wait_js("document.querySelector('#ai-settings [role=status]').textContent==='连接已保存'")
        self.assertEqual(self.js('return '+state),'success')
        self.js("document.querySelector('#ai-new').click()")
        self.assertEqual(self.js("return document.querySelector('#ai-format').value"),'responses')
        self.assertEqual(self.js('return '+state),'untested')

    def test_capture_alias_review_cancel_and_save(self):
        name, spelling = "blue background", "blue_background"
        tag = self.db.get_or_create_tag(name,None)
        self.addCleanup(self.db.delete_tag,tag)
        self.page.setUrl(QUrl(self.url + '?alias-review'))
        self.wait_js("location.search==='?alias-review' && document.readyState==='complete' && document.querySelectorAll('.media-card').length===5")
        for save in (False,True):
            self.stage_import_choice(True,source_tags=[spelling])
            self.wait_js("document.querySelector('.ai-proposal')?.title.includes('统一为「blue background」')")
            self.assertTrue(self.js("return !document.querySelector('#editor-ai-tool').open && document.querySelector('.ai-tool-status').textContent.includes('待审核')"))
            self.js("document.querySelector('#editor-ai-tool > summary').click()")
            self.js("document.querySelector('.ai-proposal').click();document.querySelector('[data-ai-op=edit]').click()")
            self.assertEqual(self.js("return document.querySelector('#modal [data-edit=target]').value"),f't{tag}')
            self.js("document.querySelector('#modal-cancel').click()")
            self.js("document.querySelector('[data-ai-op=accept]').click()")
            self.wait_js("document.querySelector('.ai-status').textContent.includes('已加入编辑草稿')")
            self.assertIsNone(self.db.find_tag(spelling,None))
            if not save:
                self.js("document.querySelector('[data-editor=cancel]').click()")
                self.answer_dialog()
                self.wait_js("!location.hash.startsWith('#edit') && document.querySelector('#editor-page').hidden")
                self.assertIsNone(self.db.find_tag(spelling,None))
                continue
            self.js("document.querySelector('#editor-save').click()")
            self.wait_js("document.querySelector('#modal').open")
            self.assertIn('blue_background',self.js("return document.querySelector('#modal-body').textContent"))
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js("!location.hash.startsWith('#edit')")
            self.assertEqual(self.db.find_tag(spelling,None)['id'],tag)

    def test_ai_cross_page_group_and_all(self):
        self.service.diagnostics.clear()
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name='合成连接',format='responses',base='http://localhost:11434/v1',model='vision'))
        with patch.object(ai_api,'request',return_value={'data':[{'id':'vision','supported_reasoning_efforts':['low','high']}]}):
            self.service.ai_catalogs.read(store.resolve({'id':store.public()[0]['id']}),refresh=True)
        self.js(f"location.hash='#edit?ids={self.gid}'")
        self.wait_js("!!document.querySelector('.editor-item') && !!document.querySelector('.ai-picker')")
        self.assertTrue(self.js("return !document.querySelector('[data-ai-member]') && !document.querySelector('#editor-ai-tool').open"))
        self.js("document.querySelector('[data-editor=choose-members]').click()")
        self.wait_js("document.querySelector('#editor-ai-tool').open && document.querySelectorAll('[data-ai-member]').length===30")
        self.wait_js("!!document.querySelector('[data-ai-effort] option[value=low]')")
        self.js("const s=document.querySelector('[data-ai-effort]');s.value='low';s.dispatchEvent(new Event('change',{bubbles:true}))")
        self.js("document.querySelector('[data-ai-member]').click();document.querySelector('[data-editor=list-page][data-page=\"1\"]').click()")
        self.wait_js(f"!!document.querySelector('#editor-item-list [data-media-id=\"{self.members[30]}\"]')")
        self.js("document.querySelector('[data-ai-member]').click();document.querySelector('[data-editor=choose-members]').click()")
        self.assertTrue(self.js("return !document.querySelector('[data-ai-member]') && document.querySelector('#member-selection small').textContent==='已选 2 项' && document.querySelector('[data-ai-scope]').value==='selected'"))
        self.js("document.querySelector('[data-editor=choose-members]').click()")
        self.assertTrue(self.js("return document.querySelector('[data-ai-member]').checked"))
        self.js("document.querySelector('.editor-bulk > summary').click()")
        self.wait_js("document.querySelector('.editor-bulk').open && !document.querySelector('[data-ai-member]')")
        self.js("document.querySelector('#editor-ai-tool > summary').click()")
        marker='ai_group_review'
        suggestion=dict(action='add',name=marker,category='general',reason='synthetic',target='')
        with patch('src.web.ai_api.suggest',return_value=[suggestion]) as predict:
            self.js("document.querySelector('[data-ai-op=run]').click()")
            self.wait_js("document.querySelector('.ai-status').textContent.includes('完成 2 件')")
            self.assertEqual(predict.call_count,2)
            self.assertEqual({c.args[1]['title'] for c in predict.call_args_list},{'page-0.png','page-30.png'})
            self.js("document.querySelector('.ai-proposal').click();document.querySelector('[data-ai-op=next]').click()")
            self.assertTrue(self.js("return !document.querySelector('.ai-proposal.selected') && document.querySelector('[data-ai-op=accept]').disabled"))
            self.js("document.querySelector('[data-ai-op=prev]').click()")
            self.assertTrue(self.js("return document.querySelector('.ai-proposal').classList.contains('selected')"))
            self.js("document.querySelector('[data-ai-op=all]').click()")
            self.wait_js("document.querySelector('.ai-status').textContent.includes('已加入编辑草稿')")
            self.assertNotIn(marker,[r['name'] for r in self.db.list_tags()])
            self.js("const s=document.querySelector('[data-ai-scope]');s.value='all';s.dispatchEvent(new Event('change',{bubbles:true}));document.querySelector('[data-ai-op=run]').click()")
            self.wait_js("document.querySelector('.ai-status').textContent.includes('完成 65 件')",timeout=45)
            self.assertEqual(predict.call_count,67)
            self.assertEqual({(c.args[0]['model'],c.args[0]['effort']) for c in predict.call_args_list},{('vision','low')})
            with patch.object(ai_api,'suggest',side_effect=ai_api.AIConnectionError('API 返回 HTTP 401')) as rejected:
                self.js("document.querySelector('[data-ai-op=refresh-analysis]').click()")
                self.wait_js("document.querySelector('#modal').open && document.querySelector('#modal-title').textContent==='AI 连接失败'")
                self.assertEqual(rejected.call_count,1)
                self.js("document.querySelector('#modal-cancel').click()")
            self.js("document.querySelector('[data-editor=cancel]').click()")
            self.answer_dialog()
            self.wait_js("!location.hash.startsWith('#edit')")
            self.assertNotIn(marker,[r['name'] for r in self.db.list_tags()])
            batches=[e for e in map(json.loads,self.service.diagnostics.snapshot()['text'].splitlines()) if e['event']=='ai.batch']
            self.assertEqual([(e['status'],e['metrics']) for e in batches],[
                ('finished',dict(completed=2,failed=0)),('finished',dict(completed=65,failed=0)),
                ('interrupted',dict(completed=0,failed=1))])

    def test_topbar_identifies_demo_data(self):
        self.assertTrue(self.js("return document.querySelector('#demo-badge').hidden"))
        with patch.object(self.service, "demo", True, create=True):
            self.page.setUrl(QUrl(self.url + "?demo-test#settings"))
            self.wait_js("document.querySelector('#crumb')?.textContent==='设置' && !document.querySelector('#demo-badge').hidden")
            self.assertEqual(self.js("return document.querySelector('#demo-badge').textContent"), "演示数据")
            self.assertTrue(self.js("return document.querySelector('#help').getAttribute('href')==='/guide.html'"))

    def test_two_tabs_edit_undo_redo_and_conflict(self):
        before = self.db.annotation_snapshot([self.single])
        self.addCleanup(self.db.restore_annotations, before)
        self.assertTrue(self.js("return [...document.querySelector('.top-actions').children].filter(node=>!node.hidden).map(node=>node.id).join() === 'help'"))
        with self.second_page() as other:
            for page in (self, other):
                page.open_editor()
            self.submit_field('alias', 'first tab name')
            other.submit_field('notes', 'second tab note')
            def fields():
                row = self.db.get_media(self.single)
                return row['alias'], row['notes']
            self.assertEqual(fields(), ('first tab name', 'second tab note'))
            self.wait_js("document.body.dataset.page==='library' && document.querySelector('#editor-page').hidden")
            self.assertTrue(self.js("""
                document.activeElement.blur();
                const event = new KeyboardEvent('keydown', {key:'z', ctrlKey:true, bubbles:true, cancelable:true});
                return !document.body.dispatchEvent(event);
            """))
            self.wait_js("document.querySelector('#toast').textContent==='已撤销'")
            self.assertEqual(fields(), (before[self.single]['alias'], 'second tab note'))
            self.js("document.body.dispatchEvent(new KeyboardEvent('keydown', {key:'Z', ctrlKey:true, shiftKey:true, bubbles:true, cancelable:true}));")
            self.wait_js("document.querySelector('#toast').textContent==='已重做'")
            self.assertEqual(fields(), ('first tab name', 'second tab note'))
            for page in (self, other):
                page.open_editor()
            self.submit_field('notes', 'newest value')
            other.submit_field('notes', 'outdated draft', conflict=True)
            self.assertEqual(fields(), ('first tab name', 'newest value'))
            self.assertEqual(other.js("return document.querySelector('[data-field=notes]').value"), 'outdated draft')

    def test_cookbook_search_navigation_and_step_images(self):
        self.page.setUrl(QUrl(self.url + 'guide.html#merge'))
        image = "document.querySelector('article#merge figure img')"
        self.wait_js(f"{image}?.naturalWidth > 0")
        self.assertEqual(self.js("return document.querySelector('article h1').textContent"),
                         self.js("return guideChapters.flatMap(c=>c.recipes).find(r=>r.id==='merge').title"))
        self.assertTrue(self.js("""
            const all = guideChapters.flatMap(c => [c, ...c.recipes]);
            return new Set(all.map(item => item.id)).size === all.length &&
                guideChapters.every(c => c.recipes.every(r => r.steps.length && guideImages[r.id]?.length >= 2 &&
                    guideImages[r.id].every(caption => typeof caption === 'string' && caption.trim())));
        """))
        from src.web.server import STATIC
        bundled = {path.name for path in (STATIC / 'guide-images').glob('*.webp')}
        expected = self.js("return Object.entries(guideImages).flatMap(([id, steps]) => steps.map((_,i) => id+'-'+(i+1)+'.webp'))")
        self.assertEqual(set(expected), bundled)
        self.assertTrue(self.js("return document.querySelector('.roam-prev').disabled"))
        self.assertEqual(self.js("return document.querySelectorAll('figure img').length"), 1)
        self.assertEqual(self.js("return performance.getEntriesByType('resource').filter(r=>r.name.includes('/guide-images/')).length"), 1)
        self.js("document.querySelector('.guide-stage').scrollIntoView({block:'center'})")
        x,y=self.js("const r=document.querySelector('.guide-stage').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]")
        QTest.mouseMove(self.view.focusProxy(),QPoint(round(x),round(y)))
        self.wait_js("document.querySelector('.guide-stage:hover') && getComputedStyle(document.querySelector('.roam-next')).opacity==='1'")
        QTest.qWait(3200)  # A reading step stays put beyond the roaming preview's normal interval.
        self.assertTrue(self.js(f"return {image}.currentSrc.endsWith('/merge-1.webp')"))
        self.pointer_click('.roam-next')
        self.wait_js(f"{image}.currentSrc.endsWith('/merge-2.webp') && {image}.naturalWidth > 0")
        self.assertTrue(self.js("return document.querySelector('figcaption').textContent.includes(guideImages.merge[1])"))
        self.js("document.querySelector('.guide-pager button:last-child').click()")
        self.assertTrue(self.js("return document.querySelector('.roam-next').disabled"))
        self.js("document.querySelector('.guide-pager [aria-current]').focus()")
        QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_Home)
        self.wait_js(f"{image}.currentSrc.endsWith('/merge-1.webp')")
        self.js("document.querySelector('#guide-query').focus()")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js(f"{image}.currentSrc.endsWith('/merge-2.webp')")
        self.assertTrue(self.js(f"return document.querySelector('.guide-original').href === {image}.src"))
        self.view.resize(375, 740)
        self.wait_js("innerWidth===375")
        self.assertTrue(self.js("return document.documentElement.scrollWidth <= innerWidth"))
        self.js("window.scrollTo(0,0);window.guideAtTop=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.guideAtTop=true))")
        self.wait_js("window.guideAtTop && scrollY===0")
        self.pointer_click('.guide-brand')
        self.wait_js("document.querySelector('.guide-index') && !document.querySelector('figure img')")
        self.pointer_click('#guide-query')
        self.js("""const q=document.querySelector('#guide-query'); q.value='合并标签';
            q.dispatchEvent(new InputEvent('input', {bubbles:true}));""")
        self.wait_js("document.querySelector('.recipe-list a[href=\"#merge\"]')")
        result = '.recipe-list a[href="#merge"]'
        self.js(f"document.querySelector({json.dumps(result)}).scrollIntoView({{block:'center'}})")
        self.pointer_click(result)
        self.wait_js("document.querySelector('article#merge')")
        self.page.triggerAction(QWebEnginePage.WebAction.Back)
        self.wait_js("document.querySelector('#guide-query')?.value === '合并标签'")
        self.page.triggerAction(QWebEnginePage.WebAction.Forward)
        self.wait_js(f"{image}?.naturalWidth > 0")
        offline = QUrl.fromLocalFile(str(STATIC / 'guide.html'))
        offline.setFragment('keyboardPaging')
        self.page.setUrl(offline)
        self.wait_js("document.querySelector('article#keyboardPaging img')?.naturalWidth>0")
        self.js("document.querySelector('#guide-query').focus()")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js("document.querySelector('figure img').currentSrc.endsWith('/keyboardPaging-2.webp')")
        self.js("const q=document.querySelector('#guide-query');q.value='Chat Completions';q.dispatchEvent(new Event('input',{bubbles:true}))")
        self.wait_js("!!document.querySelector('.recipe-list a[href=\"#aiConnections\"]')")
        self.js("document.querySelector('.recipe-list a[href=\"#aiConnections\"]').click()")
        self.wait_js("document.querySelectorAll('#aiConnections .guide-protocols dt').length===5")
        self.js("document.querySelector('.guide-pager button:last-child').click()")
        self.wait_js("document.querySelector('figure img').currentSrc.endsWith('/aiConnections-6.webp') && document.querySelector('figure img').naturalWidth>0")

    def test_guide_directory_shortcuts_and_article_jumps(self):
        self.page.setUrl(QUrl(self.url+'guide.html'))
        self.wait_js("!!document.querySelector('.guide-index')")
        self.assertTrue(self.js("""
            const chapters=guideChapters, links=[...document.querySelectorAll('.guide-index h2 a')];
            return links.length===chapters.length && links.every((a,i)=>a.hash==='#'+chapters[i].id)
                && [...document.querySelectorAll('.guide-shortcuts a')].every(a=>
                    chapters.some(c=>c.recipes.some(r=>a.hash==='#'+r.id)));
        """))
        self.js("document.querySelector('.guide-index-heading button').click()")
        self.assertTrue(self.js("""
            const links=[...document.querySelectorAll('.guide-index li a')];
            const ids=guideChapters.flatMap(c=>c.recipes.map(r=>r.id));
            return links.length===ids.length && links.every((a,i)=>a.hash==='#'+ids[i] && a.offsetWidth);
        """))
        self.js("document.querySelector('.guide-index a[href=\"#ai\"]').click()")
        self.wait_js("!!document.querySelector('.recipe-list a[href=\"#aiUsage\"]')")
        self.js("document.querySelector('.recipe-list a[href=\"#aiConnections\"]').click()")
        self.wait_js("!!document.querySelector('article#aiConnections img')?.naturalWidth")
        self.assertTrue(self.js("""
            document.querySelector('.guide-jumps button').click();
            const box=document.querySelector('.guide-stage').getBoundingClientRect();
            return box.top>document.querySelector('.guide-bar').getBoundingClientRect().bottom
                && box.top<innerHeight && document.querySelector('.guide-article li strong').textContent.includes('AI 连接');
        """))
        self.js("document.querySelector('.guide-related a').click()")
        self.wait_js("!!document.querySelector('article#aiTagging')")
        self.assertTrue(self.js("return document.querySelector('.guide-toc [aria-current]').hash==='#aiTagging'"))
        self.view.resize(320,700)
        self.wait_js("innerWidth===320 && !document.querySelector('#guide-outline').open")
        self.js("document.body.classList.add('dark');document.querySelector('.guide-brand').click()")
        self.wait_js("!!document.querySelector('.guide-index')")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))

    def test_guide_finds_everyday_questions_and_restores_search(self):
        self.page.setUrl(QUrl(self.url+'guide.html'))
        self.wait_js("!!document.querySelector('.guide-index')")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Slash)
        self.wait_js("document.activeElement.id==='guide-query'")
        for words,topic in [('插件怎么安装','extension'),('照片去重','similar'),('误删怎么恢复','recovery'),
                            ('图片不见了','pathScan'),('AI费用太高','aiUsage'),('ai 怎么省钱','aiUsage'),
                            ('作者别名','authorAliases'),('标签合并','merge'),('怎么批量修改标签','bulk'),
                            ('拼音首字母','tagSearch'),('Danbooru Ugoira','danbooru'),('宝可梦','aiTagging')]:
            with self.subTest(words=words):
                self.js("const q=document.querySelector('#guide-query');q.value="+json.dumps(words)+
                        ";q.dispatchEvent(new Event('input',{bubbles:true}))")
                self.assertEqual(self.js("return document.querySelector('.recipe-list a')?.hash"),'#'+topic)
        self.assertIn('宝可梦',self.js("return document.querySelector('.recipe-list mark').textContent"))
        self.js("document.querySelector('.recipe-list a').click()")
        self.wait_js("document.querySelector('.guide-questions details[open]')?.textContent.includes('宝可梦')")
        self.js("document.querySelector('.guide-return').click()")
        self.wait_js("location.hash.startsWith('#search=') && document.querySelector('#guide-query').value==='宝可梦'")
        self.js("document.querySelector('.recipe-list a').click()")
        self.wait_js("!!document.querySelector('.guide-return')")
        self.js("location.hash='search='+encodeURIComponent('<no-such-result>')")
        self.wait_js("!!document.querySelector('.guide-all') && !document.querySelector('.recipe-list')")
        self.assertTrue(self.js("return !document.querySelector('no-such-result') && !!document.querySelector('.guide-shortcuts a')"))

    def test_capture_guide_lists_each_site_and_searches_media_formats(self):
        self.page.setUrl(QUrl(self.url+'guide.html#extensionWork'))
        self.wait_js("document.querySelectorAll('#extensionWork h3').length===7")
        self.assertEqual(self.js("return [...document.querySelectorAll('#extensionWork h3')].map(n=>n.textContent)"),
                         ['Pixiv','X','Tenor','TikTok','哔哩哔哩','Rule34.xxx','Danbooru'])
        self.assertIn('MP4',self.js("return document.querySelector('#extensionWork').textContent"))
        self.js("location.hash='search='+encodeURIComponent('Danbooru Ugoira')")
        self.wait_js("document.querySelector('.recipe-list a[href=\"#danbooru\"]')")
        self.js("document.querySelector('.recipe-list a[href=\"#danbooru\"]').click()")
        self.wait_js("document.querySelector('#danbooru .guide-protocols dd')?.textContent.includes('AVIF')")

    def test_ai_tagging_guide_shows_series_and_display_reasons(self):
        self.page.setUrl(QUrl(self.url + 'guide.html#aiTagging'))
        self.wait_js("document.querySelector('#aiTagging img')?.naturalWidth>0 && document.querySelector('#aiTagging').textContent.includes('完成选择')")
        self.assertIn("宝可梦", self.js("return document.querySelector('#aiTagging').textContent"))
        self.assertIn("标签优先用中文", self.js("return document.querySelector('#aiTagging').textContent"))
        self.assertIn("nsfw_(because_dirty)", self.js("return document.querySelector('#aiTagging').textContent"))
        self.js("document.querySelector('.guide-pager button:nth-last-child(2)').click()")
        self.wait_js("document.querySelector('figure img').currentSrc.endsWith('/aiTagging-7.webp') && document.querySelector('figure img').naturalWidth>0")
        self.js("document.querySelector('.guide-pager button:last-child').click()")
        self.wait_js("document.querySelector('figure img').currentSrc.endsWith('/aiTagging-8.webp') && document.querySelector('figure img').naturalWidth>0")
        self.assertIn("nsfw_(because_other)", self.js("return document.querySelector('figcaption').textContent"))

    def test_two_tabs_adding_tags_keep_separate_drafts(self):
        with self.second_page() as other:
            for page, name in ((self,'First tab tag'), (other,'Second tab tag')):
                page.open_editor()
                page.js(f"document.querySelector('#editor-new-tag').value={json.dumps(name)};document.querySelector('[data-editor=new-tag]').click()")
            transfer=self.js("""
                const dataTransfer=new DataTransfer();
                document.querySelector('#editor-current-tags [data-pick-tag^=tn]').dispatchEvent(new DragEvent('dragstart',{bubbles:true,dataTransfer}));
                return dataTransfer.types.map(type=>[type,dataTransfer.getData(type)]);
            """)
            self.assertTrue(transfer)
            accepted=other.js(f"""
                const dataTransfer=new DataTransfer();
                for(const [type,value] of {json.dumps(transfer)})dataTransfer.setData(type,value);
                const target=document.querySelector('[data-drop-category="Many tags"]');
                const options={{bubbles:true,cancelable:true,dataTransfer}};
                target.dispatchEvent(new DragEvent('drop',options));
                return !target.dispatchEvent(new DragEvent('dragover',options));
            """)
            self.assertFalse(accepted)
            for page in (self,other):
                page.js("document.querySelector('#editor-save').click()")
                page.wait_js("document.querySelector('#modal').open")
                page.js("document.querySelector('#modal-submit').click()")
                if page is self:
                    self.wait_js("!location.hash.startsWith('#edit')")
                else:
                    other.wait_js("document.querySelector('#modal-error').textContent.includes('其他页面')")
            self.assertIn('Second tab tag（未分类）',other.js("return document.querySelector('#modal-body').textContent"))
            first=self.db.find_tag('First tab tag',None)['id']
            self.addCleanup(self.db.delete_tag,first)
            self.assertIn(first,self.db.get_tag_ids_for_media(self.single))
            self.assertIsNone(self.db.find_tag('Second tab tag',None))

    def test_two_profiles_claim_only_one_capture_and_clear_other_banner(self):
        from test_capture import CaptureTests
        with self.second_page(shared=False) as other:
            other.open_editor()
            self.open_editor()
            uid = CaptureTests.upload(self, CaptureTests.payload(self, count=1))
            self.addCleanup(self.service.release_upload, uid)
            self.service.capture_finish(uid)
            for page in (self, other):
                page.wait_js("!document.querySelector('#capture-banner').hidden")
            self.js("document.querySelector('[data-editor=cancel]').click()")
            self.wait_js(f"location.hash.includes('upload={uid}') && document.querySelector('[data-field=alias]')?.value==='Synthetic collection'")
            self.wait_js("document.querySelector('#capture-banner').hidden")
            other.wait_js("document.querySelector('#capture-banner').hidden")
            self.assertNotIn('upload=', other.js("return location.hash"))
            self.assertIsNone(self.service.capture_pending)
            self.js("document.querySelector('[data-editor=cancel]').click()")
            self.answer_dialog()
            self.wait_js("!location.hash.startsWith('#edit') && document.body.dataset.page!=='edit'")
            self.assertNotIn(uid,self.service.uploads)
            self.assertTrue(self.js("return document.querySelector('#capture-banner').hidden"))

    def test_later_capture_stays_on_current_page_and_can_be_opened(self):
        from test_capture import CaptureTests

        def stage(title):
            payload = CaptureTests.payload(self, count=1)
            payload['title'] = title
            uid = CaptureTests.upload(self, payload)
            self.addCleanup(self.service.release_upload, uid)
            return self.service.capture_finish(uid)

        first = stage('海岸晨光')
        self.wait_js(f"location.hash.includes('{first['upload_id']}') && document.querySelector('[data-editor=suspend]')")
        self.js("document.querySelector('[data-editor=suspend]').click()")
        self.wait_js("document.body.dataset.page==='library' && !document.querySelector('#import-link').hidden")
        second = stage('港湾傍晚')
        self.wait_js("document.body.dataset.page==='library' && document.querySelector('#import-link').textContent.includes('2 批')")
        self.layout_guide_shot('captureQueue-2', '.topbar')
        self.js("document.querySelector('#import-link').click()")
        self.wait_js(f"document.querySelector('[data-batch-id=\"{second['upload_id']}\"]')")
        self.assertTrue(self.js(f"return location.hash.includes('{first['upload_id']}')"))
        self.capture_editor_guide('capture-notice', 'MFM_CAPTURE_NOTICE_GUIDE_DIR')

    def test_peer_settings_sync_preserves_unsaved_connection_and_shortcut(self):
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        peer = Database(self.db.path)
        self.addCleanup(peer.close)
        desktop = LibraryService(peer, runtime_mode="desktop")
        self.addCleanup(desktop.close)
        self.js("document.querySelector('[data-route=settings]').click()")
        self.wait_js("document.querySelector('#ai-new')?.disabled===false")
        self.js("""
            document.querySelector('#ai-new').click();
            window.formField=document.querySelector('#ai-name');
            formField.value='unsaved name';
            formField.dispatchEvent(new Event('input',{bubbles:true}));
            document.querySelector('#capture-shortcut').value='Alt+K';
            document.activeElement.blur();
        """)
        dark = settings.get("theme") != "dark"
        volume = 23 if settings.get("roam_volume") != 23 else 37
        desktop.post("/api/settings", {"theme": "dark" if dark else "light", "roam_volume": volume})
        self.wait_js(f"document.body.classList.contains('dark')==={json.dumps(dark)} && "
                     f"document.querySelector('[name=roam_volume]').value==='{volume}'")
        self.assertTrue(self.js("return formField.isConnected && formField.value==='unsaved name' && "
                                "document.querySelector('#capture-shortcut').value==='Alt+K'"))

    def test_peer_tag_updates_filter_options(self):
        peer = Database(self.db.path)
        self.addCleanup(peer.close)
        tid = peer.add_tag("new peer label")
        self.addCleanup(peer.delete_tag, tid)
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tid}\"]')?.textContent.includes('new peer label')")

    def test_large_filter_keeps_native_choices_and_limits_popup_rows(self):
        self.js("""
            document.querySelector('#filters-toggle').click();
            window.tagFilter=document.querySelector('#filter-tags');
            window.originalTag=tagFilter.options[0];
            tagFilter.nextElementSibling.querySelector('button').click();
        """)
        self.wait_js("document.querySelector('.select-scroll-popup [role=option]')")
        self.assertLessEqual(self.js("return document.querySelectorAll('.select-popup [role=option]').length"), 20)
        self.js("""
            const field=document.querySelector('.select-popup input');
            for (const key of ['End','Enter','Home','Enter'])
              field.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}));
        """)
        self.wait_js("tagFilter.selectedOptions.length===2 && location.hash.includes('tag_ids') && "
                     "!document.querySelector('.select-popup') && !document.querySelector('#media-grid[aria-busy]')")
        self.assertTrue(self.js("return tagFilter.options[0]===originalTag && originalTag.selected && "
                                "tagFilter.options[tagFilter.options.length-1].selected"))
        self.js("""
            tagFilter.nextElementSibling.querySelector('button').click();
            const field=document.querySelector('.select-popup input');
            field.value='tag 072';field.dispatchEvent(new Event('input',{bubbles:true}));
        """)
        self.wait_js("document.querySelectorAll('.select-popup [role=option]').length===1")
        self.js("document.querySelector('.select-popup [role=option]').click()")
        self.wait_js("tagFilter.selectedOptions.length===3 && !document.querySelector('.select-popup')")
        self.js("tagFilter.nextElementSibling.querySelector('button').click()")
        self.wait_js("document.querySelector('.select-popup [aria-selected=true]')")
        self.assertGreaterEqual(self.js("return tagFilter.options.length"), 145)

    def test_task_failure_details_and_similarity_load_on_demand(self):
        task_id = self.service.submit("failure list", lambda *_: dict(
            imported=[1,2], duplicates=[3], failed=[["<em>fixture</em>", "reason"]]), private=True)["task_id"]
        similar = self.service.submit("similarity", lambda *_: {"groups":[[
            {"id": self.single}, {"id": self.members[0]}]]}, private=True)["task_id"]
        self.js("document.querySelector('[data-route=tasks]').click()")
        selector = f'details[data-failures="{task_id}"]'
        self.wait_js(f"document.querySelector('{selector}')")
        self.js(f"window.failures=document.querySelector('{selector}'); failures.querySelector('summary').click()")
        self.wait_js("failures.textContent.includes('<em>fixture</em>：reason')")
        self.assertFalse(self.js("return !!failures.querySelector('em')"))
        self.service.submit("another task", lambda *_: {}, private=True)
        self.wait_js("document.querySelector('#task-list').textContent.includes('another task')")
        self.assertTrue(self.js("return failures.open && failures.isConnected"))
        self.js(f"document.querySelector('[data-action=similar-results][data-id=\"{similar}\"]').click()")
        self.wait_js("document.querySelector('.check-group')?.textContent.includes('Search fixture')")
        self.assertTrue(self.js("return document.querySelector('#navigation [data-route=tools]').classList.contains('active')"))

    def test_idle_tab_refreshes_after_detail_save(self):
        before = self.db.annotation_snapshot([self.single])
        self.addCleanup(self.db.restore_annotations, before)
        with self.second_page() as other:
            self.js(f"document.querySelector('[data-open=\"{self.single}\"]').click()")
            self.wait_js("document.querySelector('#detail').open")
            self.js("const n=document.querySelector('#detail-alias');n.value='visible in the other tab';"
                    "n.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-action=save-detail]').click()")
            other.wait_js("document.querySelector('#media-grid').textContent.includes('visible in the other tab')")
            self.assertEqual(self.db.get_media(self.single)['alias'],'visible in the other tab')

    def test_tag_spelling_search_across_management_editor_and_quick_tags(self):
        for name in ('宝可梦', 'look_outside', 'blue_hair', 'gloves', '黑长直', '重庆'):
            self.addCleanup(self.db.delete_tag, self.db.save_web_tag(name))
        tid = self.db.save_web_tag('博丽灵梦', aliases=['Hakurei Reimu'])
        self.addCleanup(self.db.delete_tag, tid)
        self.db.add_tags_to_medias([self.single], [tid])
        self.js("document.querySelector('#refresh').click()")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tid}\"]')")
        self.js("document.querySelector('#filters-toggle').click();"
                "document.querySelector('#filter-exclude + span button').focus()")
        self.wait_js("document.activeElement.matches('#filter-exclude + span button')")
        QTest.keyClicks(self.view.focusProxy(), 'hr')
        self.wait_js("document.querySelector('.select-popup input')?.value==='hr' && "
                     "document.querySelector('.select-popup [role=listbox]').textContent.includes('博丽灵梦')")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Escape)
        self.wait_js("!document.querySelector('.select-popup')")
        self.js("""window.enterQuery=(selector,value)=>{
            const input=document.querySelector(selector);
            input.focus();input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}));
        };enterQuery('#search','bllm')""")
        self.wait_js("document.querySelector('.card-search-match mark')?.textContent==='博丽灵梦'")
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'themes',q:'hr'}))")
        self.wait_js(f"document.querySelector('[data-rtopic=\"tag:{tid}\"]')?.textContent.includes('博丽灵梦')")
        # Optional merge suggestions can appear and disappear while the input stays focused.
        hints = dict(enabled=True, rules=[dict(type="merge", when="灵梦", value="博丽灵梦", count=2)])
        self.js(f"localStorage.setItem('mfm-habits-v1:'+{json.dumps(self.service.library_id)},"
                f"JSON.stringify({json.dumps(hints)}))")
        self.js("document.querySelector('[data-route=manage]').click()")
        self.wait_js("document.querySelector('#tag-search')")
        for query, name in (('BllM','博丽灵梦'), ('hr','博丽灵梦'), ('baokemeng','宝可梦'),
                            ('bkm','宝可梦'), ('bh','blue_hair'), ('灵梦','博丽灵梦'),
                            ('hcz','黑长直'), ('chongqing','重庆')):
            self.js(f"enterQuery('#tag-search',{json.dumps(query)})")
            self.wait_js(f"document.querySelectorAll('[data-tag-row]').length===1 && "
                         f"document.querySelector('[data-edit-tag]').textContent==={json.dumps(name)}")
            self.assertEqual(self.js("return !document.querySelector('[data-merge-hints]').hidden"),
                             query in ('BllM', '灵梦'))
        self.js("document.querySelector('[data-guide-topic=tagSearch]').focus()")
        self.wait_js("document.querySelector('#feature-help a')?.hash==='#tagSearch'")
        self.js(f"location.hash='#edit?ids={self.single}'")
        self.wait_js("document.querySelector('#editor-tag-query')")
        self.editor_tag_search('bk')
        self.assertEqual(self.js("return document.querySelector('#editor-tags').textContent"), '宝可梦')
        self.editor_tag_search('')
        self.js("document.querySelector('.editor-tag-settings').open=true;"
                "document.querySelector('#editor-setting-tag + .select-control button').click()")
        self.wait_js("document.querySelector('.select-popup input')")
        self.js("enterQuery('.select-popup input','hr')")
        self.assertEqual(self.js("return document.querySelector('.select-popup [role=listbox]').textContent"), '博丽灵梦')
        self.js("document.querySelector('.select-popup [role=option]').click()")
        self.wait_js(f"document.querySelector('#editor-setting-tag').value==='t{tid}'")
        self.js("document.querySelector('[data-editor=quick-tags]').click()")
        self.wait_js("document.activeElement.id==='quick-tag-search'")
        self.js("enterQuery('#quick-tag-search','bllm')")
        self.wait_js("document.querySelector('#quick-tag-0 strong')?.textContent==='博丽灵梦'")
        self.layout_guide_shot('tagSearch-1', '.quick-tags')
        self.js("enterQuery('#quick-tag-search','hr')")
        self.assertIn("Hakurei Reimu", self.js("return document.querySelector('#quick-tag-0').textContent"))
        self.js("enterQuery('#quick-tag-search','lo')")
        self.wait_js("document.querySelector('#quick-tag-0 strong')?.textContent==='look_outside'")
        self.assertIn("gloves", self.js("return document.querySelector('#quick-tag-list').textContent"))
        self.layout_guide_shot('tagSearch-2', '.quick-tags')
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Return)
        self.wait_js("document.querySelector('#editor-current-tags').textContent.includes('look_outside')")
        self.js("document.querySelector('.quick-tags header button').click()")
        self.wait_js("!document.querySelector('.quick-tags')")
        # New draft labels are searchable immediately, and an exact name wins over initials.
        self.js("document.querySelector('#editor-new-tag').value='bllm';"
                "document.querySelector('[data-editor=new-tag]').click();"
                "document.querySelector('[data-editor=quick-tags]').click();enterQuery('#quick-tag-search','bllm')")
        self.assertEqual(self.js("return [...document.querySelectorAll('#quick-tag-list strong')].map(n=>n.textContent)"),
                         ['bllm', '博丽灵梦'])
        self.assertEqual([row["name"] for row in self.db.get_tags_for_media(self.single)], ['博丽灵梦'])

    def test_quick_tags_keyboard_review_and_tag_manager(self):
        self.addCleanup(self.db.restore_annotations,self.db.annotation_snapshot([self.single]))
        tag=self.db.save_web_tag('海边日落',category_name='风景',aliases=['海岸晚霞'])
        self.addCleanup(self.db.delete_tag,tag)
        self.js("document.querySelector('#refresh').click()")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tag}\"]')")
        self.open_editor()
        def key(k):
            # QWebEngine delivers native key events asynchronously to its renderer.
            self.js("window.keyHandled=false;window.addEventListener('keyup',()=>window.keyHandled=true,{once:true,capture:true})")
            QTest.keyClick(self.view.focusProxy(),k)
            self.wait_js("window.keyHandled")
        key(Qt.Key.Key_F2)
        self.wait_js("document.activeElement.id==='quick-tag-search'")
        self.js("""window.quick=document.activeElement;
            window.queryQuick=value=>{quick.value=value;quick.dispatchEvent(new Event('input',{bubbles:true}))};
            quick.dispatchEvent(new CompositionEvent('compositionstart'));
            queryQuick('海岸')""")
        self.assertEqual(self.js("return document.querySelectorAll('#quick-tag-list [role=option]').length"),60)
        key(Qt.Key.Key_Return)
        self.assertFalse(self.js("return !!document.querySelector('#editor-current-tags button')"))
        self.js("quick.dispatchEvent(new CompositionEvent('compositionend'))")
        self.wait_js("document.querySelector('#quick-tag-0')?.textContent.includes('海边日落')")
        self.layout_guide_shot('quickTags-1','.quick-tags')
        key(Qt.Key.Key_Return)
        self.wait_js("document.querySelector('#editor-current-tags').textContent.includes('海边日落')")
        self.layout_guide_shot('quickTags-2','.quick-tags')
        key(Qt.Key.Key_Return)
        self.assertFalse(self.js("return !!document.querySelector('#editor-current-tags button')"))
        self.js("queryQuick('Tag 01')")
        key(Qt.Key.Key_Down)
        self.wait_js("quick.getAttribute('aria-activedescendant')==='quick-tag-1'")
        key(Qt.Key.Key_Up)
        self.assertEqual(self.js("return quick.getAttribute('aria-activedescendant')"),'quick-tag-0')
        key(Qt.Key.Key_Down)
        key(Qt.Key.Key_Return)
        self.assertTrue(self.js("""return document.activeElement===quick && quick.selectionEnd===quick.value.length
            && document.querySelector('#editor-current-tags').textContent.includes('Tag 011')"""))
        self.assertFalse(self.db.get_tags_for_media(self.single))
        self.js("queryQuick('not in the catalog')")
        key(Qt.Key.Key_Return)
        self.assertFalse(self.js("return quick.hasAttribute('aria-activedescendant')"))
        self.assertTrue(self.js("return !quick.dispatchEvent(new WheelEvent('wheel',{deltaY:600,bubbles:true,cancelable:true}))"))
        key(Qt.Key.Key_Right)
        self.assertTrue(self.js("return document.querySelector('#editor-tags').textContent.includes('Tag 001')"))
        key(Qt.Key.Key_Escape)
        self.wait_js("!document.querySelector('.quick-tags')")
        QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_S,Qt.KeyboardModifier.ControlModifier)
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertEqual([r['name'] for r in self.db.get_tags_for_media(self.single)],['Tag 011'])
        self.js("location.hash='#manage'")
        self.wait_js("document.querySelector('[data-tag-action=ai-media]')")
        self.js("document.querySelector('[data-tag-action=ai-media]').click()")
        choice=f'#ai-matches [data-mid="{self.single}"]'
        self.wait_js(f"""document.querySelector('{choice}')""")
        self.js(f"""document.querySelector('{choice}').click()""")
        self.wait_js("document.querySelector('[data-editor=quick-tags]')")
        self.js("document.querySelector('[data-editor=quick-tags]').click()")
        self.wait_js("document.activeElement.id==='quick-tag-search'")
        self.js("window.quick=document.activeElement;queryQuick('Tag 011');document.querySelector('#quick-tag-0').click()")
        self.assertFalse(self.js("return !!document.querySelector('#editor-current-tags button')"))
        self.assertEqual(len(self.db.get_tags_for_media(self.single)),1)

    def test_quick_tags_phone_touch(self):
        from src.web.server import Handler
        tag = self.db.save_web_tag('宝可梦')
        self.addCleanup(self.db.delete_tag, tag)
        original=Handler.dispatch
        def dispatch(handler,write):
            if handler.path=="/phone/progress":
                handler.rfile.read(int(handler.headers["Content-Length"]))
                return handler.json({"text":""})
            return original(handler,write)
        with patch.object(Handler,"dispatch",dispatch):
            self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
            self.view.resize(390,730)
            self.page.setUrl(QUrl(self.url+f'?phone=quick#edit?ids={self.single}'))
            self.wait_js("document.querySelector('.android [data-editor=quick-tags]')")
            self.js("document.querySelector('[data-editor=quick-tags]').scrollIntoView({block:'center'})")
            self.pointer_click('[data-editor=quick-tags]')
            self.wait_js("document.activeElement.id==='quick-tag-search'")
            self.view.resize(390,380)
            self.js("const q=document.activeElement;q.value='bkm';q.dispatchEvent(new Event('input'))")
            self.wait_js("innerHeight===380 && document.querySelector('#quick-tag-0')?.textContent.includes('宝可梦')")
            self.assertTrue(self.js("""const d=document.querySelector('.quick-tags'),r=d.getBoundingClientRect();
                return r.bottom<=innerHeight && r.left>=0 && r.right<=innerWidth && d.scrollWidth<=d.clientWidth"""))
            self.pointer_click('#quick-tag-0')
            self.wait_js("document.querySelector('#editor-current-tags').textContent.includes('宝可梦')")
            self.pointer_click('.quick-tags header button')
            self.wait_js("!document.querySelector('.quick-tags')")
            self.assertFalse(self.db.get_tags_for_media(self.single))

    def test_untouched_media_editor_does_not_create_history(self):
        before = list(self.service.undo)
        self.open_editor()
        self.js("document.querySelector('#editor-save').click()")
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertFalse(self.js("return document.querySelector('#modal').open"))
        self.assertEqual(self.service.undo, before)

    def wait_js(self, expression, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.js("return !!(" + expression + ");"):
                return
            QTest.qWait(25)
        state=self.js("return [location.hash,document.querySelector('#modal-error')?.textContent];")
        self.fail(f"Timed out: {expression}; console: {self.page.errors}; state: {state}; tasks: {self.service.get('/api/tasks',{})}")

    def answer_dialog(self, accept=True):
        self.wait_js("document.querySelector('#action-confirm')?.open")
        button = "accept" if accept else "cancel"
        self.js(f"document.querySelector('#action-confirm [value={button}]').click()")
        self.wait_js("!document.querySelector('#action-confirm')")

    def pointer_click(self, selector, modifiers=Qt.KeyboardModifier.NoModifier):
        x,y=self.js(f"const r=document.querySelector({json.dumps(selector)}).getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];")
        QTest.mouseClick(self.view.focusProxy(),Qt.MouseButton.LeftButton,modifiers,QPoint(round(x),round(y)))

    def open_roaming_grid(self):
        self.pointer_click('[data-route=roam]')
        self.wait_js("document.body.dataset.page==='roam' && document.querySelector('.rv-home-tools a')?.offsetWidth")
        self.js("document.querySelector('.rv-home-tools a').scrollIntoView({block:'center'})")
        self.pointer_click('.rv-home-tools a')
        self.wait_js("document.body.dataset.page==='browse'")

    def wheel(self, point, delta, modifiers=Qt.KeyboardModifier.NoModifier):
        self.js(f"""window.wheelDelivered=false;
            document.addEventListener('wheel',function received(e){{
                if(e.clientX!=={point.x()} || e.clientY!=={point.y()} || e.deltaY*{delta}>=0)return;
                window.wheelDelivered=true;document.removeEventListener('wheel',received,true);
            }},{{capture:true,passive:true}});""")
        target = self.view.focusProxy()
        if modifiers != Qt.KeyboardModifier.NoModifier:
            QTest.mouseMove(target, point)
            QTest.qWait(100)
        event = QWheelEvent(QPointF(point), QPointF(target.mapToGlobal(point)), QPoint(), QPoint(0, delta),
                            Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False)
        event.setTimestamp(int(time.monotonic() * 1000))
        QApplication.sendEvent(target, event)
        self.wait_js("window.wheelDelivered")
        QTest.qWait(350)  # Start the next gesture after the compositor has settled.

    def test_board_layout_crop_drag_save_phone(self):
        ids=[]
        for n in range(2):
            path=paths.MEDIA_DIR/f'风帆速写-{n+1}.png'
            harbour_scene(n).save(path)
            mid=self.db.insert_media(path.name,paths.to_rel(path),path.name,'image',path.stat().st_size,720,440)
            self.addCleanup(self.db.delete_media,mid)
            ids.append(mid)
            generate_thumbnail(path,'image',mid)
        def cleanup():
            for b in self.db.boards()["boards"]:
                if b["name"]=="海边配色":self.db.edit_board(dict(b,delete=True))
        self.addCleanup(cleanup)
        self.js("location.hash='#library?spec='+encodeURIComponent(JSON.stringify({keyword:'风帆速写'}))")
        self.wait_js("document.querySelectorAll('.media-card').length===2")
        self.js("document.querySelectorAll('[data-select]').forEach(n=>n.click());document.querySelector('[data-action=board-selected]').click()")
        self.wait_js("document.querySelectorAll('[data-card]').length===2 && document.querySelector('[data-card] img').naturalWidth")
        self.js("""window.bfield=(key,value)=>{const input=document.querySelector('[data-attr='+key+']');
          input.value=value;input.dispatchEvent(new Event('input',{bubbles:true}))};
          const name=document.querySelector('[data-board-name]');name.value='海边配色';name.dispatchEvent(new Event('input',{bubbles:true}));
          bfield('zoom',160);bfield('cx',75);bfield('w',270);bfield('h',195);""")
        rect=self.js("const r=document.querySelector('[data-card]').getBoundingClientRect();return [r.x+55,r.y+55]")
        start=QPoint(round(rect[0]),round(rect[1]))
        target=self.view.focusProxy()
        QTest.mousePress(target,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start)
        QTest.mouseMove(target,start+QPoint(10,38))
        QTest.mouseRelease(target,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start+QPoint(10,38))
        self.wait_js("parseInt(document.querySelector('[data-card]').style.left)===42")
        self.js("""document.querySelector('[data-board=note]').click();bfield('text','日落之前\\n保留海面的冷色，让帆船更亮。');
          bfield('x',42);bfield('y',270);bfield('w',300);bfield('h',128);
          for(const [i,hex] of ['#16697A','#F6B873','#9DD1D9'].entries()){
            document.querySelector('[data-board=color]').click();bfield('color',hex);
            bfield('w',110);bfield('h',96);bfield('x',364+i*122);bfield('y',270);
          }
          const port=document.querySelector('.board-port');port.scrollLeft=0;port.scrollTop=0;
          document.querySelectorAll('[data-card]')[1].click();""")
        self.view.resize(1560,1110)
        QTest.qWait(700)
        self.layout_guide_shot('inspiration-1','.mood-board')
        self.js("document.querySelector('[data-board=save]').click()")
        self.wait_js("document.querySelector('[data-boards]')?.value && !document.querySelector('.mood-board').inert")
        saved=self.db.boards()["board"]
        self.assertEqual(saved["cards"][1]["zoom"],160)
        self.assertEqual(saved["cards"][0]["x"],42)
        self.assertEqual(len(saved["cards"]),6)
        self.js("document.querySelectorAll('[data-card]')[2].click()")
        self.layout_guide_shot('inspiration-2','.board-inspector')
        for i in (2,3):
            self.js(f"bfield('y',{270+i});document.querySelector('[data-board=save]').click()")
            self.wait_js("!document.querySelector('.mood-board').inert && document.querySelector('.mood-board [role=status]').textContent.includes('已保存')")
            self.assertEqual(self.db.boards()["board"]["revision"],i)
        self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
        self.view.resize(390,840)
        self.page.setUrl(QUrl(self.url+'?phone=1#board'))
        self.wait_js("document.querySelector('#phone-nav [aria-current=page]')&&document.querySelectorAll('[data-card]').length===6")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
        self.js("document.querySelector('[data-card]').click();document.querySelector('[data-board=remove]').click()")
        self.assertEqual(len(self.db.boards()["board"]["cards"]),6)
        self.js("document.querySelector('#phone-nav [data-route=tools]').click()")
        self.answer_dialog(False)
        self.assertEqual(self.js("return document.querySelectorAll('[data-card]').length"),5)

    def test_visual_local_search_and_exhibit_reader(self):
        tag=self.db.save_web_tag('海港帆影',aliases=['港湾'])
        self.addCleanup(self.db.delete_tag,tag)
        ids=[]
        for n in range(4):
            path=paths.MEDIA_DIR/f'海港帆影-{n+1}.png'
            harbour_scene(n%3).save(path)
            mid=self.db.insert_media(path.name,paths.to_rel(path),path.name,'image',path.stat().st_size,720,440)
            ids.append(mid)
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,'image',mid)
        self.db.add_tags_to_medias(ids,[tag])
        self.view.resize(1210,1000)
        self.js("location.hash='#visual'")
        self.wait_js("document.querySelector('.work-form [name=query]')")
        self.js("document.querySelector('.work-form [name=query]').value='港湾 明亮'")
        self.layout_guide_shot('workvisual-1','.work-config')
        self.js("document.querySelector('.work-form [type=submit]').click()")
        self.wait_js("document.querySelector('.work-hit')?.textContent.includes('资料匹配')")
        self.wait_js("Array.from(document.querySelectorAll('.work-grid img')).every(n=>n.naturalWidth)")
        self.js("document.querySelector('.work-grid').scrollIntoView({block:'center',behavior:'instant'})")
        QTest.qWait(600)
        self.layout_guide_shot('workvisual-2','.work-grid')
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'themes'}))")
        self.wait_js("document.querySelector('[data-exhibit=tag]')")
        self.layout_guide_shot('exhibits-1','#rv-content .version-bar')
        self.js("document.querySelector('[data-exhibit=tag]').click()")
        self.wait_js("document.querySelector('.work-form [name=exhibit]')?.value==='tag'")
        self.js("document.querySelector('.work-form [type=submit]').click()")
        self.wait_js("document.querySelector('[data-exhibit-read]') && document.querySelector('.work-grid img')?.naturalWidth")
        self.js("document.querySelector('.work-results').scrollIntoView({block:'center',behavior:'instant'})")
        QTest.qWait(400)
        self.layout_guide_shot('exhibits-2','.work-results')
        self.js("document.querySelector('[data-exhibit-read]').click()")
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]')")
        self.assertIn('今日话题',self.js("return document.querySelector('.roam-reader-title').textContent"))

    def test_habits_opt_in_preferences_and_publisher_hint(self):
        library=json.dumps(self.service.library_id)
        self.js("location.hash='#organize'")
        self.wait_js("document.querySelector('[data-learn]')")
        self.assertFalse(self.js("return document.querySelector('[data-learn]').checked"))
        self.js("""document.querySelector('.habit-box').open=true;
            document.querySelector('[data-learn]').click()""")
        self.js(f"""import(location.origin+'/habits.js').then(h=>{{
          for(let i=0;i<2;i++){{
            h.learnAssignments({{library_id:{library}}},[{{authors:['a'],tags:['t']}}],[],[{{key:'t',name:'Tag 012'}}],[{{key:'a',name:'Creator'}}],true);
            h.rejected({library},[{{action:'add',name:'重复水印'}}]);
            h.learnMerges({{library_id:{library},tags:[{{id:4,name:'海边'}},{{id:9,name:'海岸'}}]}},{{4:9}});
            h.learn({library},[['pack','packageMedia','group/alias/yes']]);
          }}
          window.habitReady=h.rules({library},'publisher').length===1&&h.rules('unrelated','publisher').length===0;
        }})""")
        self.wait_js("window.habitReady")
        self.js("location.hash='#organize?spec='+encodeURIComponent(JSON.stringify({focus:'copies'}))")
        self.wait_js("document.querySelectorAll('[data-adjust]').length===4")
        self.layout_guide_shot('habits-1','.habit-box')
        self.js("document.querySelector('[data-pause]').click();document.querySelector('[data-adjust]').click()")
        self.wait_js("document.querySelector('.habit-box form')")
        self.layout_guide_shot('habits-2','.habit-box')
        self.js("""document.querySelector('.habit-box form [name=folder]').value='author';
            document.querySelector('.habit-box [type=submit]').click();document.querySelector('[data-pause]').click();
            document.querySelectorAll('[data-forget]')[1].click();location.hash='#packageMedia'""")
        self.wait_js("document.querySelector('[data-pack-hint]')?.textContent.includes('按发布者')")
        self.js("document.querySelector('[data-pack-hint]').click()")
        self.assertEqual(self.js("return document.querySelector('.work-form [name=naming]').value"),"alias")
        self.js("location.hash='#library'")
        self.wait_js("document.querySelectorAll('.media-card').length===5")
        self.open_editor()
        self.wait_js("document.querySelector('[data-publisher-hints]')?.textContent.includes('Tag 012')")
        self.js("document.querySelector('[data-publisher-hints] button').click()")
        self.wait_js("document.querySelector('#editor-current-tags').textContent.includes('Tag 012')")
        self.assertNotIn(self.tags[12],self.db.get_tag_ids_for_media(self.single))

    def test_organize_later_history_and_phone_layout(self):
        ids=[]
        for i in range(3):
            path=paths.MEDIA_DIR/f'海港印象 {i+1}.png'
            harbour_scene(i).save(path)
            mid=self.db.insert_media(path.name,paths.to_rel(path),path.name,"image",path.stat().st_size,720,440)
            self.addCleanup(self.db.delete_media,mid)
            ids.append(mid)
            generate_thumbnail(path,"image",mid)
        self.db.record_output(ids[-1],"图片拼接 → 图片裁剪",ids[:2])
        self.js("location.hash='#library?spec='+encodeURIComponent(JSON.stringify({keyword:'海港印象'}))")
        self.wait_js("document.querySelectorAll('.media-card').length===3")
        self.js("""document.querySelectorAll('[data-select]').forEach(n=>n.click());
          document.querySelector('[data-action=later-selected]').click()""")
        self.wait_js("document.querySelector('#toast').textContent.includes('整理中心')")
        self.js("location.hash='#organize'")
        self.wait_js("document.querySelectorAll('[data-org-id]').length===3")
        self.js("document.querySelector('[data-org-id]').click(); document.querySelector('#toast').hidden=true")
        self.layout_guide_shot('organize-1','.organize')
        self.js("document.querySelector('[data-org-toggle]').click()")
        self.wait_js("document.querySelectorAll('[data-org-id]').length===2")
        self.js("document.querySelector('[data-focus=source]').click()")
        self.wait_js("document.querySelector('[data-focus=source][aria-pressed=true]')")
        self.layout_guide_shot('organize-2','.org-filters')
        self.js("document.querySelector('[data-focus=copies]').click()")
        self.wait_js("document.querySelector('[data-focus=copies][aria-pressed=true]')")
        self.layout_guide_shot('origins-1','.organize')
        self.js("document.querySelector('.org-list [data-open]').click()")
        self.wait_js("document.querySelector('.origin-trail')?.textContent.includes('图片裁剪')")
        QTest.qWait(600)
        self.js("document.querySelector('.origin-trail').scrollIntoView({block:'center',behavior:'instant'})")
        QTest.qWait(300)
        self.layout_guide_shot('origins-2','.origin-trail')
        self.js("document.querySelector('.origin-trail [data-open]').click()")
        self.wait_js("document.querySelector('.origin-trail')?.textContent.includes('生成的副本')")
        self.js("document.querySelector('#detail [data-action=detail-close]').click()")
        self.view.resize(375,790)
        self.wait_js("innerWidth===375&&!document.querySelector('#detail').open")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))

    def test_workshop_drop_paste_and_copy_draft(self):
        self.js("location.hash='#compare'")
        self.wait_js("document.querySelector('.work-config')")
        self.js("""for (const [i, color] of ['#A06688','#419dc2'].entries()) {
            const canvas=document.createElement('canvas');canvas.width=40;canvas.height=30;
            const ctx=canvas.getContext('2d');ctx.fillStyle=color;ctx.fillRect(0,0,40,30);
            canvas.toBlob(blob=>{
                const dt=new DataTransfer();
                dt.items.add(new File([blob],i+'.png',{type:'image/png'}));
                document.dispatchEvent(i ? new ClipboardEvent('paste',{clipboardData:dt,bubbles:true}) :
                    new DragEvent('drop',{dataTransfer:dt,bubbles:true,cancelable:true}));
            });
        }""")
        self.wait_js("document.querySelectorAll('.work-item').length===2")
        self.assertFalse(self.service.uploads)
        self.js("document.querySelector('.work-form [type=submit]').click()")
        self.wait_js("document.querySelector('.work-comparison img')?.naturalWidth===40")
        self.js("document.querySelector('.work-body [data-view=diff]').click()")
        self.assertEqual(self.js("return document.querySelector('.work-comparison').dataset.mode"),'diff')
        self.js("document.querySelector('#refresh').click()")
        self.wait_js("document.querySelector('.work-comparison img')?.naturalWidth===40 && document.querySelectorAll('.work-item').length===2")
        self.js("document.querySelector('[data-import-copy]').click()")
        self.wait_js("document.querySelector('#editor-save') && document.querySelector('.editor-preview img')?.naturalWidth===40")
        self.assertEqual(len(self.service.uploads),1)
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.answer_dialog(True)
        self.wait_js("document.body.dataset.page!=='edit'")
        self.assertFalse(self.service.uploads)

    def test_workshop_flow_presets_color_chain_and_phone(self):
        mids=[]
        for n in range(3):
            path=paths.MEDIA_DIR/f"海上日记 {n+1}.png"
            harbour_scene(n).save(path)
            mid=self.db.insert_media(path.name,paths.to_rel(path),path.name,"image",path.stat().st_size,720,440)
            mids.append(mid)
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,"image",mid)

        def click(selector):
            self.wait_js(f"document.querySelector({json.dumps(selector)}) && !document.querySelector({json.dumps(selector)}).disabled")
            self.js(f"document.querySelector({json.dumps(selector)}).click()")

        def process(tool,amount):
            click(f'[data-use-tool={tool}]')
            self.wait_js(f"document.body.dataset.page==='{tool}' && document.querySelectorAll('.work-selected .work-item').length==={amount}")

        def run():
            click('.work-form [type=submit]')
            self.wait_js("document.querySelector('.work-results:not([hidden]) h3') || document.querySelector('.work-error')",20)
            self.assertFalse(self.js("return document.querySelector('.work-error')?.textContent"))

        self.js("location.hash='#library?spec='+encodeURIComponent(JSON.stringify({keyword:'海上日记'}))")
        self.wait_js("document.querySelectorAll('.media-card').length===3")
        click(f'[data-select="{mids[1]}"]')
        click('[data-action=selection-tools]')
        self.wait_js("document.querySelector('[data-use-tool=palette]')")
        self.layout_guide_shot('toolFlow-1','#modal')
        process('palette',1)
        run()
        self.wait_js("document.querySelector('.work-preview')?.naturalWidth")
        self.view.resize(1160,1040)
        self.js("document.querySelector('#toast').hidden=true;document.querySelector('.work-results').scrollIntoView({block:'start'})")
        self.layout_guide_shot('toolFlow-2','.work-results')
        click('[data-find-color]')
        self.wait_js("document.body.dataset.page==='colors' && document.querySelector('input[name=color]')?.value!=='#579dc9'")
        self.js("const f=document.querySelector('.work-form'); f.elements.tolerance.value=27; f.elements.area.value=15")
        run()
        self.wait_js("document.querySelectorAll('[data-hit]').length>=2")
        for mid in mids[:2]:
            click(f'[data-hit="{mid}"]')
        click('[data-process-rows]')
        process('collage',2)
        self.js("const f=document.querySelector('.work-form'); f.elements.edge.value=240")
        click('.work-presets summary')
        self.js("document.querySelector('[data-presets] [data-name]').value='双图预览'")
        click('[data-presets] [data-save]')
        self.wait_js("document.querySelector('.preset-list b')?.textContent==='双图预览'")
        self.js("document.querySelector('#toast').hidden=true")
        self.layout_guide_shot('toolPresets-1','.work-config')
        click('[data-defaults]')
        self.assertEqual(self.js("return document.querySelector('[name=edge]').value"),"600")
        click('[data-presets] [data-apply]')
        self.assertEqual(self.js("return document.querySelector('[name=edge]').value"),"240")
        run()
        self.wait_js("document.querySelector('.work-preview')?.naturalWidth===488")
        click('[data-defaults]')
        click('[data-last]')
        self.assertEqual(self.js("return document.querySelector('[name=edge]').value"),"240")
        self.js("document.querySelector('#toast').hidden=true;document.querySelector('.work-presets').scrollIntoView({block:'center'})")
        self.layout_guide_shot('toolPresets-2','.work-presets')
        click('[data-presets] [data-delete]')
        self.assertFalse(self.js("return !!document.querySelector('.preset-list b')"))
        self.js("document.querySelector('.work-results').scrollIntoView({block:'start'})")
        self.layout_guide_shot('toolFlow-3','.work-results')
        click('[data-process-result]')
        process('crop',1)
        self.wait_js("document.querySelector('.work-selected img')?.naturalWidth===488")
        self.js("document.querySelector('[name=width]').value=180")
        run()
        self.wait_js("document.querySelector('.work-preview')?.naturalWidth===180")
        click('[data-back-origin]')
        self.wait_js("document.querySelectorAll('.media-card').length===3 && document.querySelector('.card-check:checked')")
        self.assertEqual(self.js("return document.querySelector('#search').value"),"海上日记")
        self.assertEqual(int(self.js("return document.querySelector('.card-check:checked').dataset.select")),mids[1])

        self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
        self.view.resize(375,740)
        self.page.setUrl(QUrl(self.url+'?phone=toolflow#library'))
        self.wait_js("document.querySelector('#phone-nav') && document.querySelectorAll('.media-card').length===8")
        click(f'.card-preview[data-open="{mids[0]}"]')
        click('[data-action=detail-tools]')
        process('crop',1)
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
        run()
        click('[data-process-result]')
        process('wallpaper',1)
        click('[data-back-origin]')
        self.wait_js("document.querySelector('#detail[open] [data-action=detail-tools]')")

    def test_workshop_media_tools_and_guide(self):
        """Exercise every new tool through the authenticated desktop web UI."""
        import subprocess
        ids = []

        def register(path, kind):
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, kind, path.stat().st_size,
                                       720, 440, duration=3 if kind == 'video' else None,
                                       phash=compute_phash(path) if kind == 'image' else None)
            self.addCleanup(self.db.delete_media, mid)
            generate_thumbnail(path, kind, mid)
            ids.append(mid)
            return mid

        scenes = []
        for n in range(3):
            im = harbour_scene(n)
            path = paths.MEDIA_DIR / f"海湾帆影-{n+1:02}.png"
            im.save(path)
            register(path, "image")
            scenes.append(im)
        self.db.record_capture_members("海湾帆影", 4, [(1,ids[0]),(3,ids[1])])
        path = paths.MEDIA_DIR / "帆船动图.gif"
        scenes[0].save(path,save_all=True,append_images=scenes[1:],duration=200,loop=0)
        animated = register(path,'animation')
        has_av = paths.find_tool("ffmpeg") and paths.find_tool("ffprobe")
        if has_av:
            for i in range(2):
                path = paths.MEDIA_DIR / f"帆船短片-{i+1}.mp4"
                subprocess.run([paths.find_tool('ffmpeg'),'-v','error','-y','-framerate','1','-start_number','1',
                    '-i',str(paths.MEDIA_DIR / '海湾帆影-%02d.png'),'-f','lavfi','-i','sine=duration=3',
                    '-vf','fps=15','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(path)],check=True)
                register(path,"video")
        self.js("document.querySelector('#navigation [data-route=tools]').click()")
        self.wait_js("document.querySelectorAll('.tool-card').length===25")
        self.js("document.querySelector('[data-pin=compare]').click()")
        self.assertEqual(self.js("return document.querySelector('.tool-card').dataset.route"),'compare')
        self.js("""document.querySelector('[data-pin=compare]').click();
            const s=document.querySelector('.tool-top input');s.value='按颜色';s.dispatchEvent(new Event('input'))""")
        self.assertEqual(self.js("return document.querySelectorAll('.tool-card').length"),1)
        self.js("const s=document.querySelector('.tool-top input');s.value='';s.dispatchEvent(new Event('input'))")
        self.layout_guide_shot('tools-1')
        self.view.resize(1280,920)
        a,b,c=ids[:3]
        jobs = dict(lookup=[a], compare=[a,b], gaps=[], colors=[], convertPictures=[a,c],
                    crop=[a], collage=[a,b,c], split=[a], wallpaper=[a], palette=[a],
                    inspect=[a], frames=[animated], statistics=[], audit=[], packageMedia=[a,b])
        if has_av:
            v,other=ids[-2:]
            jobs.update(sheet=[v], soundClip=[v], videoClip=[v], makeGif=[v], videoMatch=[v,other])
        for tool, sources in jobs.items():
            self.js(f"document.querySelector('.tool-card[data-route={tool}]').click()")
            self.wait_js(f"document.body.dataset.page==='{tool}' && document.querySelector('.work-config')")
            self.assertEqual(self.js("return document.querySelector('.work-config [data-guide-topic]').dataset.guideTopic"),"work"+tool)
            if sources:
                self.js("document.querySelector('[data-library]').click()")
                for mid in sources:
                    selector = f'.work-picker [data-pick="{mid}"]'
                    self.wait_js(f"document.querySelector('{selector}')")
                    self.js(f"document.querySelector('{selector}').click()")
                self.js("document.querySelector('[data-finish]').click()")
            options = dict(crop=dict(x=100,y=40,width=500,height=320),collage=dict(edge=300),
                colors=dict(color='#1a697e'),audit=dict(focus='small',small=460),lookup=dict(distance=24),
                videoClip=dict(seconds=2),soundClip=dict(seconds=2,fade=.3),makeGif=dict(seconds=2))
            self.js(f"""const f=document.querySelector('.work-form');
                for (const [k,v] of Object.entries({json.dumps(options.get(tool,{}))})) {{
                  f.elements[k].value=v;f.elements[k].dispatchEvent(new Event('change',{{bubbles:true}}))
                }}""")
            QTest.qWait(80)
            self.layout_guide_shot(f'work{tool}-1','.work-config')
            self.js("document.querySelector('.work-form button[type=submit]').click()")
            self.wait_js("document.querySelector('.work-results:not([hidden]) h3') || document.querySelector('.work-error')",20)
            self.assertFalse(self.js("return document.querySelector('.work-error')?.textContent"),tool)
            if tool in ('colors','audit','lookup','gaps'):
                self.wait_js("document.querySelector('.work-results [data-open]')")
            if tool in ('palette','crop','wallpaper','collage','frames','sheet','makeGif'):
                self.wait_js("document.querySelector('.work-preview')?.naturalWidth")
            if tool=='compare':
                self.js("document.querySelector('.work-body [data-view=slide]').click()")
                self.wait_js("document.querySelector('.work-comparison[data-mode=slide] img')?.naturalWidth")
            if tool=='statistics':
                self.assertTrue(self.js("return !!document.querySelector('.work-bar')"))
            if tool=='videoMatch':
                self.assertTrue(self.js("return !!document.querySelector('.work-pair')"))
            if tool=='videoClip':
                self.wait_js("document.querySelector('.work-body video')?.videoWidth>0")
                self.wait_js("document.querySelector('.work-body video').readyState>=2")
                QTest.qWait(600)
            if os.environ.get('MFM_LAYOUT_GUIDE_DIR'):
                self.js("""document.querySelector('#toast').hidden=true;
                    document.querySelector('.work-results').scrollIntoView({block:'start'})""")
                QTest.qWait(100)
                self.layout_guide_shot(f'work{tool}-2')
            self.view.resize(375,780)
            self.wait_js("innerWidth===375")
            self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"),tool)
            self.view.resize(1280,920)
            self.js("document.querySelector('#tools-back').click()")
            self.wait_js("document.querySelector('.tool-card[data-route=lookup]')")
        self.layout_guide_shot('tools-2')
        self.js("document.querySelector('.tool-history [data-action=work-result]').click()")
        self.wait_js("document.querySelector('.work-results:not([hidden]) h3')")
        self.assertFalse(self.service.uploads)

    def test_version_comparison_and_metadata_warning(self):
        from PIL import ImageDraw
        ids=[]
        for index,(w,h) in enumerate(((600,400),(300,200))):
            path=paths.MEDIA_DIR/f'海边日落-{index+1}.png'
            pic=Image.new("RGB",(w,h),"#e6b87e")
            draw=ImageDraw.Draw(pic)
            draw.ellipse((w*.52,h*.25,w*.72,h*.55),fill="#fff3c4")
            draw.rectangle((0,h*.49,w,h),fill="#448d98")
            draw.polygon([(0,h*.23),(w*.38,h*.63),(w*.6,h),(0,h)],fill="#215563")
            pic.save(path)
            mid=self.db.insert_media(path.name, paths.to_rel(path), path.name, 'image',path.stat().st_size,w,h,phash="1234")
            ids.append(mid)
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,'image',mid)
        self.db.save_editor([dict(id=ids[0],notes="保留原尺寸用于印刷",links=[dict(url="https://example.org/sunset",alias="")])])
        self.js("document.querySelector('[data-route=tools]').click()")
        self.wait_js("document.querySelector('.tool-card[data-route=duplicates]')")
        self.js("document.querySelector('.tool-card[data-route=duplicates]').click()")
        self.wait_js("document.querySelector('[data-check=similar]')")
        self.js("document.querySelector('[data-check=similar]').click()")
        self.wait_js("document.querySelector('#similar-threshold')&&!document.querySelector('.check-start button').disabled")
        self.js("document.querySelector('.check-start button').click()")
        self.wait_js("document.querySelectorAll('[data-candidate]').length===2")
        self.js("""document.querySelectorAll('[data-candidate]').forEach(n=>n.click());
          document.querySelector('[data-versions]').click()""")
        self.wait_js("document.querySelector('.version-pair')?.textContent.includes('保留原尺寸')")
        self.js(f"""document.querySelector('[name=preferred][value="{ids[0]}"]').click();
          document.querySelector('.versions').scrollIntoView({{block:'center'}})""")
        self.layout_guide_shot('versions-1','.versions')
        self.js("document.querySelector('[data-keep]').click()")
        self.wait_js("document.querySelector('[data-review]')&&document.querySelector('.versions').textContent.includes('主版本')")
        self.layout_guide_shot('versions-2','.versions')
        self.assertEqual(self.db.version_members(ids[1]),ids)
        self.js(f"""document.querySelector('[data-candidate="{ids[1]}"]').click();
          document.querySelector('[data-remove-check]').click()""")
        self.wait_js("document.querySelector('#modal[open] .check-warning')?.textContent.includes('保留项')")
        self.assertIn("来源链接",self.js("return document.querySelector('#modal-body').textContent"))
        self.js("document.querySelector('#modal-cancel').click();document.querySelector('[data-review]').click()")
        self.view.resize(375,790)
        self.wait_js("innerWidth===375&&document.querySelector('[data-detach]')")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
        self.js("document.querySelector('[data-detach]').click()")
        self.wait_js("document.querySelector('.versions').textContent.includes('没有记录')")
        self.js("document.querySelector('[data-clear-check]').click();document.querySelectorAll('[data-candidate]').forEach(n=>n.click());document.querySelector('[data-versions]').click()")
        self.wait_js("document.querySelector('[data-ignore]')")
        self.js("document.querySelector('[data-ignore]').click()")
        self.wait_js("document.querySelector('.check-empty')&&document.querySelector('[data-review]')")
        self.js("document.querySelector('[data-review]').click()")
        self.wait_js("document.querySelectorAll('[data-candidate]').length===2")

    def test_tools_similar_manual_review_cancel_and_remove(self):
        ids = []
        for index, value in enumerate(('a00', 'a01', 'ffff', 'fffe')):
            path = paths.MEDIA_DIR / f'compare-{index}.png'
            Image.new('RGB', (140,90), (50,80,90+index)).save(path)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, 'image',
                                       path.stat().st_size, 140, 90, phash=value)
            ids.append(mid)
            generate_thumbnail(path, 'image', mid)
            self.addCleanup(self.db.delete_media, mid)
        self.pointer_click('#navigation [data-route=tools]')
        self.wait_js("document.querySelector('.tool-card[data-route=duplicates]')")
        self.pointer_click('.tool-card[data-route=duplicates]')
        self.wait_js("document.querySelector('[data-check=similar]')")
        self.pointer_click('[data-check=similar]')
        self.wait_js("document.querySelector('[data-available]')?.textContent.includes('4 张') && !document.querySelector('.check-start button').disabled")
        selected_threshold = """return [document.querySelector('#similar-threshold').valueAsNumber,
            document.querySelector('.check-threshold output').value]"""
        self.assertEqual(self.js(selected_threshold), [8, '8'])
        x, y, width = self.js("""const rect=document.querySelector('#similar-threshold').getBoundingClientRect();
            return [rect.x+rect.width/2, rect.y+rect.height/2, rect.width]""")
        start = QPoint(round(x), round(y))
        end = QPoint(round(x + width / 2 - 2), round(y))
        target = self.view.focusProxy()
        QTest.mousePress(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
        QTest.mouseMove(target, end)
        QTest.mouseRelease(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
        self.wait_js("document.querySelector('.check-threshold output').value==='16'")
        QTest.keyClick(target, Qt.Key_Home)
        self.wait_js("document.querySelector('.check-threshold output').value==='0'")
        self.assertEqual(self.js(selected_threshold), [0, '0'])
        QTest.keyClick(target, Qt.Key_Right)
        self.wait_js("document.querySelector('.check-threshold output').value==='1'")
        self.assertEqual(self.js(selected_threshold), [1, '1'])
        self.pointer_click('.check-start button')
        self.wait_js("document.querySelectorAll('[data-candidate]').length===4")
        self.assertTrue(self.js("""return document.querySelector('.check-summary').textContent.includes('阈值 1')
            && document.querySelectorAll('.check-group').length===2 && document.querySelector('[data-remove-check]').disabled"""))
        self.pointer_click('[data-candidate]')
        self.pointer_click('.check-preview')
        self.wait_js("document.querySelector('#detail[open] .detail-preview img')?.naturalWidth===140")
        self.pointer_click('#detail [data-action=detail-close]')
        self.wait_js("!document.querySelector('dialog[open]') && document.querySelector('[data-candidate]:checked')")
        self.js("document.querySelectorAll('[data-candidate]')[2].click()")
        self.pointer_click('[data-remove-check]')
        self.wait_js("document.querySelector('#modal[open] #remove-mode')")
        self.assertIn('2 项', self.js("return document.querySelector('#modal-body').textContent"))
        self.assertFalse(self.js("return !!document.querySelector('#modal .check-warning')"))
        self.pointer_click('#modal-cancel')
        self.wait_js("!document.querySelector('#modal').open")
        self.js("document.querySelectorAll('[data-candidate]')[1].click()")
        self.pointer_click('[data-remove-check]')
        self.wait_js("document.querySelector('#modal[open] .check-warning')")
        self.pointer_click('#modal-cancel')
        self.wait_js("!document.querySelector('#modal').open")
        self.assertTrue(all(self.db.get_media(mid) for mid in ids))
        self.js("document.querySelectorAll('[data-candidate]')[1].click()")
        self.pointer_click('[data-remove-check]')
        self.wait_js("document.querySelector('#modal[open] #remove-mode')")
        self.js("document.querySelector('#remove-mode').value='record';document.querySelector('#modal-submit').click()")
        self.wait_js("!document.querySelector('#modal').open && document.querySelector('.check-empty')")
        self.assertEqual(sum(self.db.get_media(mid) is not None for mid in ids),2)
        for entry in self.db.list_archives():
            if entry['payload']['media']['id'] in ids:
                self.assertFalse(entry['file_trashed'])
                self.db.restore_archive(entry['id'])
        self.pointer_click('#tools-back')
        self.wait_js("document.querySelector('.tool-history [data-action=similar-results]')")
        self.pointer_click('.tool-history [data-action=similar-results]')
        self.wait_js("document.querySelectorAll('[data-candidate]').length===4")
        self.assertEqual(self.js(selected_threshold), [1, '1'])
        self.view.resize(375,790)
        self.wait_js("innerWidth===375")
        self.assertTrue(self.js("""return document.documentElement.scrollWidth<=innerWidth &&
            document.querySelector('#similar-threshold').getBoundingClientRect().width>=100 &&
            document.querySelector('.check-start button').getBoundingClientRect().right<=innerWidth"""))
        self.js("""const candidates=document.querySelectorAll('[data-candidate]');
            candidates[0].click();candidates[1].click();document.querySelector('[data-compare-check]').click()""")
        self.wait_js("document.body.dataset.page==='compare' && document.querySelectorAll('.work-item').length===2")

    def test_source_search_page_query_group_picker_and_local_drop(self):
        self.pointer_click('#navigation [data-route=tools]')
        self.wait_js("document.querySelector('.tool-card[data-route=source]')")
        self.assertFalse(self.js("return !!document.querySelector('#navigation [data-route=source]')"))
        self.js("""window.sent=[];
            HTMLAnchorElement.prototype.click=function(){ sent.push([this.href,this.rel,this.target]) };
            document.querySelector('[data-route=source]').click()""")
        self.wait_js("document.querySelector('#other-view .source-empty')")
        QTest.keyClick(self.view.focusProxy(),Qt.Key_F,Qt.ControlModifier)
        self.wait_js("document.activeElement.id==='source-query'")
        self.pointer_click('[data-engine="0"]')
        self.wait_js("document.activeElement.id==='source-query' && !sent.length && document.querySelector('.source-status').textContent.includes('请先输入')")
        words = "海 & 天 #1 + ？"
        self.js(f"document.activeElement.value={json.dumps(words)}")
        QTest.keyClick(self.view.focusProxy(),Qt.Key_Return)
        self.wait_js("sent.length===1")
        self.assertEqual(self.js("""const [href,rel,target]=sent[0], u=new URL(href);
            return [u.origin+u.pathname,[...u.searchParams],rel,target]"""),
            ["https://www.bing.com/search", [["q",words]], "noopener noreferrer","_blank"])
        self.pointer_click('[data-engine="3"]')
        self.wait_js("sent.length===2 && new URL(sent[1][0]).hostname==='search.bilibili.com'")
        self.pointer_click('[data-source-library]')
        self.wait_js(f"""document.querySelector('[data-pick="{self.gid}"]')""")
        self.js(f"""document.querySelector('[data-pick="{self.gid}"]').click()""")
        self.wait_js("document.querySelectorAll('[data-pick]').length===60")
        self.js("""document.querySelector('[data-pick-page][data-page="1"]:not(:disabled)').click()""")
        self.wait_js("document.querySelectorAll('[data-pick]').length===5")
        self.js("document.querySelector('[data-pick]').click()")
        self.wait_js("document.querySelector('.source-player img')?.naturalWidth===80")
        self.js("""const canvas=document.createElement('canvas');canvas.width=23;
            canvas.toBlob(blob=>{ const dt=new DataTransfer();
              dt.items.add(new File([blob],'local-only.png',{type:'image/png'}));
              document.dispatchEvent(new DragEvent('drop',{dataTransfer:dt,bubbles:true}));
            })""")
        self.wait_js("document.querySelector('.source-player img')?.naturalWidth===23")
        self.assertTrue(self.js("""return document.querySelector('#source-query').value==='local-only'
            && location.hash==='#source' && sent.length===2 && !document.querySelector('dialog[open]')"""))
        self.view.resize(360,740)
        self.wait_js("innerWidth===360")
        self.assertTrue(self.js("""return document.documentElement.scrollWidth<=innerWidth &&
            [...document.querySelectorAll('.source-services a,.source-query-row button')].every(el=>
              el.getBoundingClientRect().right<=innerWidth)"""))
        self.js("history.back()")
        self.wait_js("!document.querySelector('.source-finder') && document.querySelector('.tool-grid') && location.hash==='#tools'")
        self.js("history.back()")
        self.wait_js("document.body.dataset.page==='library' && document.querySelectorAll('.media-card').length===5")

    def test_source_search_image_card_detail_and_return(self):
        self.js("""window.saved=[];
            HTMLAnchorElement.prototype.click=function(){saved.push([this.download,this.href])}""")
        card=f'.media-card[data-id="{self.single}"]'
        x,y=self.js(f"""const card=document.querySelector('{card}');card.scrollIntoView({{block:'center'}});
            const r=card.querySelector('.card-preview').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]""")
        QTest.mouseMove(self.view.focusProxy(), QPoint(round(x),round(y)))
        self.wait_js(f"document.querySelector('{card}').matches(':hover')")
        self.assertFalse(self.js("return !!document.querySelector('.media-card [data-action=find-source]')"))
        self.pointer_click(card+' .card-preview')
        self.wait_js("document.querySelector('#detail[open] [data-action=find-source]')")
        self.pointer_click('#detail [data-action=detail-close]')
        self.wait_js("!document.querySelector('dialog[open]')")
        self.assertFalse(self.js("return !!document.querySelector('.card-source, [data-action=find-source]')"))
        self.pointer_click(card+' .card-preview')
        self.wait_js("document.querySelector('#detail[open] [data-action=find-source]')")
        self.pointer_click('#detail [data-action=find-source]')
        self.wait_js("document.querySelector('.source-dialog[open] img')?.naturalWidth===80")
        self.assertEqual(self.js("return document.querySelector('#source-query').value"), "Search fixture")
        self.assertTrue(self.js("""return document.querySelector('[data-method=sound]').hidden &&
            [...document.querySelectorAll('.source-services a')].every(a=>a.protocol==='https:' && a.rel.includes('noreferrer'))"""))
        self.js("""[...document.querySelectorAll('.source-terms button')].find(b=>b.textContent==='Creator').click()""")
        self.assertEqual(self.js("return document.querySelector('#source-query').value"), "Creator")
        self.pointer_click('[data-source-library]')
        self.wait_js("document.querySelector('[data-pick]')")
        self.pointer_click('[data-picker-close]')
        self.wait_js("document.querySelector('.source-player img').offsetWidth>0")
        self.assertEqual(self.js("return document.querySelector('#source-query').value"), "Creator")
        self.js("""Object.defineProperty(navigator,'clipboard',{value:{
            write:async items=>{const blob=await items[0].getType('image/png');
              const bitmap=await createImageBitmap(blob);window.copied=[bitmap.width,bitmap.height];bitmap.close()}
        }})""")
        self.pointer_click('[data-copy-frame]')
        self.wait_js("window.copied?.join(',')==='80,120' && document.querySelector('.source-status').textContent.includes('已复制')")
        self.pointer_click('[data-save-frame]')
        self.wait_js("saved[0]?.[0]==='search-frame.png' && saved[0][1].startsWith('blob:')")
        QTest.keyClick(self.view.focusProxy(),Qt.Key_Escape)
        self.wait_js("document.querySelector('#detail[open]') && !document.querySelector('.source-dialog[open]')")
        self.js("""window.originHash=location.hash; const note=document.querySelector('#detail-notes');
            note.value='尚未保存'; note.dispatchEvent(new Event('input',{bubbles:true}))""")
        self.pointer_click('#detail [data-action=find-source]')
        self.wait_js("document.querySelector('.source-dialog[open] img')?.naturalWidth===80")
        self.pointer_click('[data-source-close]')
        self.wait_js("document.querySelector('#detail[open]') && location.hash===originHash && !document.querySelector('.source-finder')")
        self.assertEqual(self.js("return document.querySelector('#detail-notes').value"), "尚未保存")

    @unittest.skipUnless(paths.find_tool("ffmpeg"), "requires FFmpeg")
    def test_source_search_audio_only_and_local_paste(self):
        import wave
        audio = paths.MEDIA_DIR / "standalone-song.wav"
        with wave.open(str(audio), "wb") as sound:
            sound.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
            sound.writeframes(bytes(2 * 22050 * 4))
        mid = self.db.insert_media(audio.name,paths.to_rel(audio),audio.name,"audio",audio.stat().st_size)
        self.addCleanup(self.db.delete_media,mid)
        self.js("""location.hash='#source';window.downloads=[];
            HTMLAnchorElement.prototype.click=function(){downloads.push(this.download)};
            const createURL=URL.createObjectURL;
            URL.createObjectURL=blob=>{window.lastBlob=blob;return createURL(blob)}""")
        self.wait_js("document.querySelector('[data-source-library]')")
        self.pointer_click('[data-source-library]')
        self.wait_js(f"""document.querySelector('[data-pick="{mid}"]')""")
        self.js(f"""document.querySelector('[data-pick="{mid}"]').click()""")
        self.wait_js("document.querySelector('.source-player audio')?.readyState>=2")
        self.assertTrue(self.js("""return document.querySelector('[data-method=picture]').hidden &&
            document.querySelector('[data-method=sound]').ariaPressed==='true' &&
            !document.querySelector('[data-save-frame]') && !downloads.length"""))
        self.js("document.querySelector('.source-player audio').currentTime=1")
        self.pointer_click('[data-clip]')
        self.wait_js("downloads[0]==='search-audio.wav' && window.lastBlob?.type==='audio/wav'")
        self.assertEqual(self.js("return lastBlob.size"), 44 + 3 * 22050 * 2)
        self.js("""const dt=new DataTransfer();dt.items.add(new File([lastBlob],'pasted.wav',{type:'audio/wav'}));
            document.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true}))""")
        self.wait_js("document.querySelector('#source-query').value==='pasted'")
        self.assertTrue(self.js("""return document.querySelector('.source-player audio').src.startsWith('blob:')
            && !document.querySelector('[data-clip]') && downloads.length===1"""))

    @unittest.skipUnless(paths.find_tool("ffmpeg"), "requires FFmpeg")
    def test_source_search_video_frame_audio_clip_and_reader(self):
        import subprocess
        source = paths.MEDIA_DIR / 'source-lookup.webm'
        subprocess.run([paths.find_tool("ffmpeg"),'-y','-v','error','-f','lavfi','-i','testsrc2=s=160x90:r=6',
                        '-f','lavfi','-i','sine=frequency=440','-t','5','-c:v','libvpx-vp9','-threads','1',
                        '-c:a','libopus',str(source)],check=True,timeout=20)
        mid = self.db.insert_media(source.name,paths.to_rel(source),source.name,'video',source.stat().st_size,160,90)
        self.addCleanup(self.db.delete_media,mid)
        self.js("""window.saved=[];HTMLAnchorElement.prototype.click=function(){saved.push(this.download)};
            location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery',q:'source-lookup'}))""")
        self.wait_js(f"""document.querySelector('.rv-gallery [data-rstar="{mid}"]')""")
        self.js(f"""document.querySelector('.rv-gallery [data-rstar="{mid}"]').previousElementSibling.click()""")
        self.wait_js("document.querySelector('#roam-reader video')?.videoWidth===160")
        self.assertFalse(self.js("return !!document.querySelector('[data-reader=source], #roam-reader [data-action=find-source]')"))
        self.pointer_click('[data-reader=detail]')
        self.wait_js("document.querySelector('#detail[open] .detail-preview video')?.videoWidth===160")
        self.js("""window.originPlayer=document.querySelector('#detail .detail-preview video');
            originPlayer.pause();originPlayer.currentTime=2""")
        self.wait_js("!originPlayer.seeking && originPlayer.currentTime===2")
        self.pointer_click('#detail [data-action=find-source]')
        self.wait_js("""((v)=>v?.readyState>=2 && !v.seeking && v.currentTime===2)(document.querySelector('.source-dialog video'))""")
        self.pointer_click('[data-save-frame]')
        self.wait_js("saved[0]==='search-frame.png'")
        self.pointer_click('[data-method=sound]')
        self.wait_js("document.querySelector('.source-services').textContent.includes('AudioTag')")
        self.pointer_click('[data-clip]')
        self.wait_js("saved[1]==='search-audio.wav'")
        self.pointer_click('[data-source-close]')
        self.wait_js("document.querySelector('#detail[open] .detail-preview video')===originPlayer && originPlayer.currentTime===2")
        self.assertFalse(self.js("return !!document.querySelector('.source-dialog video')"))
        self.pointer_click('#detail [data-action=detail-close]')
        self.wait_js("!document.querySelector('#detail[open]') && document.querySelector('#roam-reader[open] video')")

    def test_empty_search_keeps_blinking_caret_clear_in_both_themes(self):
        for dark in (False, True):
            self.js(f"document.body.classList.toggle('dark',{json.dumps(dark)});")
            self.js("document.querySelector('#search').focus()")
            self.assertTrue(self.js("""
                const input=document.querySelector('#search'), css=getComputedStyle(input);
                return input.matches(':focus:placeholder-shown') && !!input.getAttribute('aria-label')
                  && getComputedStyle(input, '::placeholder').opacity==='0'
                  && css.caretColor===css.color && parseFloat(css.paddingLeft)>0;
            """))
            self.assertTrue(self.js("""
                const input=document.querySelector('#search');input.blur();
                return !!input.placeholder && getComputedStyle(input, '::placeholder').opacity!=='0';
            """))

    def test_roam_search_matches_library_focus_and_keeps_keyboard_controls(self):
        self.js("location.hash='#roam'")
        self.wait_js("document.querySelector('.rv-home-gallery .rv-work')")
        for dark, area in ((True, '.rv-home-tools'), (False, '.rv-home-gallery')):
            self.js(f"document.body.classList.toggle('dark',{json.dumps(dark)})")
            if area == '.rv-home-gallery':
                self.pointer_click('[data-rjump]')
                self.wait_js("document.activeElement.id==='rv-gallery-title'")
            selector = area + ' .rv-search input'
            self.pointer_click(selector)
            self.wait_js(f"document.activeElement.matches('{selector}')")
            self.assertEqual(self.js("""
                const input=document.activeElement, css=getComputedStyle(input);
                return [css.outlineStyle,css.boxShadow,getComputedStyle(input,'::placeholder').opacity,
                    css.caretColor===css.color,input.autocomplete,input.spellcheck];
            """), ['none', 'none', '0', True, 'off', False])
            self.wait_js("getComputedStyle(document.activeElement.form).boxShadow!=='none'")
            QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_A)
            self.wait_js(f"document.activeElement.matches('{selector}') && document.activeElement.value==='a'")
            QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Tab)
            self.wait_js("document.activeElement.matches('.rv-search button:focus-visible')")
            self.assertNotEqual(self.js("return getComputedStyle(document.activeElement).outlineStyle"), 'none')

    def test_motion_keeps_controls_in_place_during_rapid_actions(self):
        motion = self.js("return matchMedia('(prefers-reduced-motion: no-preference)').matches")
        self.assertEqual(self.js("""
            const toggle=document.querySelector('#filters-toggle'), panel=document.querySelector('#filters');
            toggle.click();
            const animated=panel.getAnimations().length>0;
            toggle.click(); toggle.click(); toggle.click();
            return [animated,panel.hidden,panel.getAnimations().length,toggle.getAttribute('aria-expanded')];
        """), [motion, True, 0, 'false'])
        self.js(f"document.querySelector('[data-select=\"{self.single}\"]').click()")
        self.wait_js("!document.querySelector('#selection-bar').hidden")
        self.pointer_click('#group-selected')
        self.wait_js("document.querySelector('#modal[open]')")
        self.assertEqual(self.js("""
            const panel=document.querySelector('#modal'), close=document.querySelector('#modal-cancel');
            const bounds=()=>JSON.stringify(close.getBoundingClientRect());
            const start=bounds();
            const animated=getComputedStyle(panel).animationName!=='none';
            for(const animation of panel.getAnimations()) animation.finish();
            return [animated,bounds()===start, panel.contains(document.activeElement)];
        """), [motion, True, True])
        self.pointer_click('#modal-cancel')
        self.wait_js("!document.querySelector('#modal').open")
        self.pointer_click('#group-selected')
        self.wait_js("document.querySelector('#modal[open]')")
        self.pointer_click('#modal-cancel')
        self.wait_js("!document.querySelector('dialog[open]')")
        self.pointer_click('#clear-selection')
        self.wait_js("document.querySelector('#selection-bar').hidden && !document.querySelector('.card-check:checked')")

    def test_live_search_ime_abort_and_return_to_same_query(self):
        self.js("""const original=window.fetch;
            window.queries=[];
            window.fetch=(url,options)=>{
                if (String(url).startsWith('/api/media?') && options.priority!=='low') {
                    const key=JSON.parse(new URL(url,location.href).searchParams.get('spec')).keyword;
                    window.queries.push(key);
                    if (key==='fixture' && !window.held) {
                        window.held=options.signal;
                        return new Promise((resolve,reject)=>held.addEventListener('abort',()=>reject(held.reason)));
                    }
                }
                return original(url,options);
            };
            window.inputText=(value,ime=false)=>{
                const input=document.querySelector('#search');
                input.focus();
                input.value=value;
                input.dispatchEvent(new InputEvent('input',{bubbles:true,isComposing:ime}));
            };
            inputText('未提交',true);""")
        QTest.qWait(320)
        self.assertEqual(self.js("return window.queries"), [])
        self.js("inputText('f');inputText('fix');inputText('fixture');")
        self.wait_js("window.held && !held.aborted")
        self.assertEqual(self.js("return queries"), ["fixture"])
        self.js("inputText('extra');inputText('fixture');")
        self.wait_js("held.aborted && document.querySelectorAll('.media-card').length===1 && !document.querySelector('#media-grid[aria-busy]')")
        self.assertEqual(self.js("return queries"), ["fixture","fixture"])
        self.js("""inputText('extra');document.querySelector('#search').dispatchEvent(
            new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));""")
        self.wait_js("document.querySelectorAll('.media-card').length===3")
        self.js("inputText('route-change');location.hash='#tools';")
        self.wait_js("document.body.dataset.page==='tools'")
        QTest.qWait(280)
        self.assertNotIn("route-change", self.js("return queries"))

    def test_search_keeps_focus_and_caret(self):
        self.js("const input=document.querySelector('#search');input.focus();input.value='fixture';input.setSelectionRange(3,3);input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.wait_js("location.hash.includes('fixture') && document.querySelectorAll('.media-card').length===1")
        self.assertEqual(self.js("return [document.activeElement.id,document.querySelector('#search').selectionStart,document.querySelector('#search').selectionEnd];"), ["search",3,3])
        self.assertEqual(self.js("return getComputedStyle(document.querySelector('#search')).outlineStyle;"), "none")

    def test_word_search_exclusion_relax_and_phone(self):
        from urllib.parse import urlencode
        tag = self.db.save_web_tag("海岸风景", aliases=["海边"])
        self.addCleanup(self.db.delete_tag, tag)
        for n in range(3):
            path = paths.MEDIA_DIR / ("帆船习作 " + str(n+1) + ".png")
            harbour_scene(n).save(path)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, "image", path.stat().st_size, 720, 440)
            self.addCleanup(self.db.delete_media, mid)
            generate_thumbnail(path, "image", mid)
            self.db.add_tags_to_medias([mid], [tag])
            if n == 2:
                self.db.save_editor([{"id":mid,"notes":"黄昏"}])
        address = '#library?'+urlencode(dict(spec=json.dumps({"keyword":"海边 帆船 -黄昏"})))
        self.js("location.hash="+json.dumps(address))
        self.wait_js("document.querySelectorAll('.card-search-match mark').length===2")
        self.assertEqual(self.js("return document.querySelector('.search-match-source').textContent"),"同类名称")
        self.wait_js("document.querySelectorAll('.card-preview img').length===2 && [...document.querySelectorAll('.card-preview img')].every(n=>n.naturalWidth)")
        self.layout_guide_shot('wordSearch-1', '#library-view')
        self.js("const s=document.querySelector('#search');s.value+=' 远山';s.dispatchEvent(new Event('input'))")
        self.wait_js("document.querySelector('[data-action=less-words]')")
        self.layout_guide_shot('wordSearch-2', '#library-view')
        self.pointer_click('[data-action=less-words]')
        self.wait_js("document.querySelectorAll('.card-search-match mark').length===2")
        self.pointer_click('#filters-toggle')
        self.wait_js("document.querySelector('#filters').getAnimations().length===0 && !document.querySelector('#filters').hidden")
        self.js("document.querySelector('[data-guide-topic=wordSearch]').focus()")
        self.wait_js("document.querySelector('#feature-help a')?.hash==='#wordSearch'")
        self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
        self.view.resize(375,740)
        self.page.setUrl(QUrl(self.url+'?phone=wordSearch'+address))
        self.wait_js("document.querySelector('#phone-nav') && document.querySelectorAll('.card-search-match mark').length===2")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'compact',q:'海边 帆船 -黄昏'}))")
        self.wait_js("document.querySelectorAll('.rv-work').length===2 && document.querySelector('.rv-card-text').textContent.includes('同类名称')")

    def test_media_content_search_highlights_plain_text_in_grid_and_list(self):
        old = self.db.get_media(self.single)
        self.addCleanup(self.db.save_editor, [{
            "id": self.single, **{key: old[key] or "" for key in ("alias", "description", "notes")},
        }])
        self.db.save_editor([{"id": self.single, "alias": "海岸手记", "description": "傍晚的海岸",
                              "notes": "留作雨夜场景参考 <b>取景</b>"}])
        search = """
            const input = document.querySelector('#search');
            input.focus();
            input.value = '雨夜';
            input.dispatchEvent(new InputEvent('input', {bubbles:true}));
        """
        self.js(search)
        self.wait_js("document.querySelectorAll('.media-card').length === 1 && document.querySelector('.card-search-match mark')?.textContent === '雨夜'")
        self.assertEqual(self.js("return document.querySelector('.search-match-source').textContent"), "个人备注")
        self.assertIn("<b>取景</b>", self.js("return document.querySelector('.card-search-match').textContent"))
        self.assertFalse(self.js("return !!document.querySelector('.card-search-match b')"))

        self.pointer_click('#list-view')
        self.wait_js("document.querySelector('.media-grid.list .card-search-match mark')?.textContent === '雨夜' && !document.querySelector('#media-grid').hasAttribute('aria-busy')")
        self.view.resize(375, 740)
        self.wait_js("innerWidth===375")
        self.assertTrue(self.js("return document.documentElement.scrollWidth <= innerWidth"))
        self.pointer_click('#grid-view')
        self.wait_js("document.querySelector('#grid-view[aria-pressed=true]') && !document.querySelector('.media-grid.list')")
        self.js("location.hash='#browse'")
        self.wait_js("document.querySelector('.media-grid.roam') && document.querySelectorAll('.media-card').length === 5")
        self.js(search)
        self.wait_js("document.querySelector('.media-grid.roam .card-search-match mark')?.textContent === '雨夜'")
        self.pointer_click('#clear-filters')
        self.wait_js("document.querySelectorAll('.media-card').length === 5 && !document.querySelector('.card-search-match')")

    def test_tab_focus_in_both_themes(self):
        for dark in (False, True):
            with self.subTest(dark=dark):
                self.js(f"document.body.classList.toggle('dark', {json.dumps(dark)});")
                self.pointer_click('#search')
                QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Tab)
                self.wait_js("document.activeElement.id==='filters-toggle'")
                self.assertEqual(self.js("""
                    const style = getComputedStyle(document.activeElement);
                    return [style.outlineStyle, style.boxShadow, style.textDecorationLine];
                """), ['none', 'none', 'underline'])
                QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Space)
                self.wait_js("document.activeElement.getAttribute('aria-expanded')==='true'")
                QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Space)
                self.wait_js("document.activeElement.getAttribute('aria-expanded')==='false'")

    def test_rule34_sidebar_artists_from_page_to_editor(self):
        import io
        from pathlib import Path
        from PySide6.QtTest import QSignalSpy
        page_url='https://rule34.xxx/index.php?page=post&s=view&id=456'
        loaded=QSignalSpy(self.page.loadFinished)
        self.page.setHtml("""<ul id="tag-sidebar">
            <li class="tag-type-artist tag"><a href="?page=wiki&amp;s=view&amp;search=line_artist">?</a></li>
            <li class="tag-type-artist tag"><a href="?page=post&amp;s=list&amp;tags=color_artist">color artist</a></li>
            <li class="tag-type-artist tag"><a href="?page=post&amp;s=list&amp;tags=artist_request">artist request</a></li>
            <li class="tag-type-general"><a href="?page=post&amp;s=list&amp;tags=landscape">landscape</a></li></ul>
            <ul id="stats"><li>Posted by: uploader</li></ul>
            <div class="link-list"><a href="https://wimg.rule34.xxx/images/7/fixture.png">Original image</a></div>""",QUrl(page_url))
        self.assertTrue(loaded.wait(6000))
        script=(Path(__file__).resolve().parents[1]/'app/extension/rule34.js').read_text(encoding='utf8')
        payload=self.js(script.replace('export function','function')+';return readRule34Page()')
        uid=self.service.capture_prepare(payload)['upload_id']
        self.addCleanup(self.service.release_upload,uid)
        png=io.BytesIO()
        Image.new('RGB',(40,24),'#51896d').save(png,'PNG')
        png.seek(0)
        self.service.capture_upload(uid,0,png,len(png.getvalue()));self.service.capture_finish(uid)
        self.page.setUrl(QUrl(self.url+'#edit?upload='+uid))
        self.wait_js("document.querySelectorAll('#editor-current-authors [data-pick-author]').length===2")
        self.assertEqual(self.js("return [...document.querySelectorAll('#editor-current-authors button')].map(n=>n.textContent.trim())"),
                         ['line_artist ×','color_artist ×'])

    def test_extension_work_panel_preview_select_and_open(self):
        import base64
        import io
        from pathlib import Path
        from PIL import ImageDraw
        from PySide6.QtWebEngineCore import QWebEngineScript
        popup = Path(__file__).resolve().parents[1]/'app'/'extension'/'work.html'
        items=[]
        for sky, sun, hills in [('#c5e5ee','#ffe0a0','#386854'),('#d5d7e7','#f5ce86','#556785'),
                                ('#f2dac4','#df913b','#6a7659')]:
            img=Image.new('RGB',(140,90),sky)
            draw=ImageDraw.Draw(img)
            draw.ellipse((81,10,108,37),fill=sun)
            draw.polygon([(0,59),(32,30),(78,55),(108,43),(140,61),(140,90),(0,90)],fill=hills)
            buf=io.BytesIO();img.save(buf,'PNG')
            items.append(dict(type='image',preview='data:image/png;base64,'+base64.b64encode(buf.getvalue()).decode()))
        fixture=dict(title='山间的三个清晨', source='https://www.pixiv.net/artworks/123',
            authors=['画室小林'], items=items, origin=self.url.rstrip('/'),
            targets=[dict(origin=self.url.rstrip('/'),mode='web'),dict(origin='http://127.0.0.1:18766',mode='desktop')],tab={'id':2}, signature='fixture',
            status=dict(state='partial',count=1,positions={'2':self.single},media_ids=[self.single],drafts=['fixture-draft']))
        script=QWebEngineScript()
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
        script.setSourceCode("window.example="+json.dumps(fixture)+""";
            window.chrome={runtime:{sendMessage:async msg=>{
                if(msg.type==='work-preview')return example;
                if(msg.type==='work-select'){example.origin=msg.origin;return {ok:true};}
                if(msg.type==='work-open-item')return {shown:Boolean(window.desktopOpen)};
                if(msg.type==='work-open-draft'){
                    window.requestedDraft=msg.upload_id;
                    return {shown:Boolean(window.desktopOpen)};
                }
                window.chosen=msg.positions;return {ok:true};
            }}, tabs:{query:async()=>[],create:async ({url})=>{window.opened=url;}}};""")
        self.page.scripts().insert(script)
        self.view.resize(400,580)
        self.page.setUrl(QUrl.fromLocalFile(str(popup)))
        self.wait_js("document.querySelectorAll('#items img').length===3 && document.querySelector('#items img')?.naturalWidth>0")
        self.assertEqual(self.js("return [...document.querySelectorAll('#items input')].map(n=>n.checked)"),[True,False,True])
        self.assertIn('待确认 · 已收部分',self.js("return document.querySelector('#state').textContent"))
        self.js("document.querySelector('#target').selectedIndex=1;document.querySelector('#target').dispatchEvent(new Event('change'))")
        self.wait_js("example.origin.endsWith(':18766') && document.querySelector('#target').selectedIndex===1 && !document.querySelector('#get').disabled")
        self.layout_guide_shot('extensionWork-1','main')
        self.js("window.desktopOpen=true;document.querySelector('#destinations a').click()")
        self.wait_js("window.requestedDraft==='fixture-draft'")
        self.assertFalse(self.js("return !!window.opened"))
        self.js("window.desktopOpen=false")
        self.js("document.querySelector('#destinations a').click()")
        self.wait_js("window.opened?.endsWith('#edit?upload=fixture-draft')")
        self.js("document.querySelector('.item a').click()")
        self.wait_js(f"window.opened?.endsWith('#library?item={self.single}')")
        self.js("document.querySelector('#clear').click()")
        self.assertTrue(self.js("return document.querySelector('#get').disabled"))
        self.js("document.querySelectorAll('.item input')[2].click();document.querySelector('#get').click()")
        self.wait_js("window.chosen?.join(',')==='3' && !document.querySelector('#retry').hidden")
        self.layout_guide_shot('extensionWork-2','main')
        self.js("example.items=Array.from({length:26},()=>example.items[0]);document.querySelector('#retry').click()")
        self.wait_js("document.querySelectorAll('.item').length===24")
        self.js("document.querySelector('#next').click();document.querySelectorAll('.item input')[1].click();document.querySelector('#prev').click();document.querySelector('#get').click()")
        self.wait_js("window.chosen?.length===24 && chosen.includes(25) && !chosen.includes(26)")
        self.js("example.title='Rule34 #1234'; example.source='https://rule34.xxx/index.php?page=post&s=view&id=1234'; example.items=example.items.slice(0,1);example.authors=['line_artist','color_artist'];example.status={state:'none',count:0,positions:{},media_ids:[],drafts:[]};document.querySelector('#retry').click()")
        self.wait_js("document.querySelector('#authors').textContent.includes('line_artist、color_artist')")
        self.layout_guide_shot('rule34-3','main')
        self.js("""chrome.runtime.sendMessage=async msg=>msg.type==='work-preview'
            ? {error:'请打开作品详情页'} : {origin:example.origin,targets:example.targets};
            document.querySelector('#retry').click();""")
        self.wait_js("document.querySelector('#state').textContent==='无法读取' && !document.querySelector('#target-row').hidden")
        self.assertTrue(self.js("return document.querySelector('#desktop-pair').hidden"))
        self.assertEqual(self.js("return document.querySelector('#target').options.length"),2)

    def test_extension_status_button_keyboard_focus(self):
        from pathlib import Path
        options = Path(__file__).resolve().parents[1] / 'app' / 'extension' / 'options.html'
        self.page.setUrl(QUrl.fromLocalFile(str(options)))
        self.wait_js("document.readyState==='complete' && document.querySelector('#retry')")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Tab)
        self.wait_js("document.activeElement.id==='retry'")
        self.assertEqual(self.js("""
            const style = getComputedStyle(document.activeElement);
            return [style.outlineStyle, style.textDecorationLine];
        """), ['none', 'underline'])

    def test_card_overlays_and_favorite_star_in_library_and_roaming(self):
        group = f'.media-card[data-id="{self.gid}"]'
        self.addCleanup(self.db.save_editor, [dict(id=self.gid, favorite=self.db.get_media(self.gid)['favorite'])])
        self.js(f"""window.groupCard=()=>document.querySelector('{group}');
            window.cardStyle=(selector,prop)=>getComputedStyle(groupCard().querySelector(selector))[prop];
            groupCard().scrollIntoView({{block:'center'}});""")
        away = QPoint(5, 5)
        QTest.mouseMove(self.view.focusProxy(), away)
        self.wait_js("cardStyle('.group-count','opacity')==='0'")
        self.assertEqual(self.js("return ['.card-type','.card-check','.card-favorite'].map(s=>cardStyle(s,'opacity'));"), ['1','0','0'])
        self.assertTrue(self.js("return [...document.querySelectorAll('.media-card .card-type')].every(node=>getComputedStyle(node).opacity==='1');"))
        x,y = self.js("const r=groupCard().querySelector('.card-preview').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];")
        QTest.mouseMove(self.view.focusProxy(), QPoint(round(x),round(y)))
        self.wait_js("cardStyle('.group-count','opacity')==='1'")
        self.assertEqual(self.js("return ['.card-type','.card-check','.card-favorite'].map(s=>cardStyle(s,'opacity'));"), ['1']*3)
        self.assertEqual(self.js("return groupCard().querySelector('.card-type').textContent;"), '组')
        self.assertEqual(self.js("return cardStyle('.card-favorite svg','fill');"), 'none')
        self.pointer_click(group+' .card-favorite')
        self.wait_js("groupCard().querySelector('.card-favorite').getAttribute('aria-pressed')==='true'")
        self.assertEqual(self.js("return cardStyle('.card-favorite','backgroundColor');"), 'rgba(0, 0, 0, 0)')
        self.assertNotEqual(self.js("return cardStyle('.card-favorite svg','fill');"), 'none')
        self.assertEqual(self.js("return cardStyle('.card-favorite svg','filter');"), 'none')
        self.pointer_click(group+' .card-check')
        QTest.mouseMove(self.view.focusProxy(), away)
        self.wait_js("groupCard().querySelector('.card-check').checked && !groupCard().matches(':hover') && cardStyle('.card-check','opacity')==='1'")
        self.assertEqual(self.js("return cardStyle('.group-count','opacity');"), '0')
        self.assertEqual(self.js("return cardStyle('.card-favorite','opacity');"), '1')
        self.js("groupCard().querySelector('.card-check').focus();")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Tab)
        self.wait_js("groupCard().matches(':has(:focus-visible)') && cardStyle('.group-count','opacity')==='1'")
        self.js("document.querySelector('#list-view').click();")
        self.wait_js("groupCard()?.closest('.list') && !document.querySelector('#media-grid').hasAttribute('aria-busy') && cardStyle('.card-check','opacity')==='1'")
        self.assertEqual(self.js("return cardStyle('.group-count','opacity');"), '0')
        self.js("groupCard().scrollIntoView({block:'center'});")
        x,y = self.js("const r=groupCard().querySelector('.card-check').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];")
        QTest.mouseMove(self.view.focusProxy(), QPoint(round(x),round(y)))
        self.wait_js("groupCard().querySelector('.card-check').matches(':hover')")
        self.pointer_click(group+' .card-check')
        self.wait_js("!groupCard().querySelector('.card-check').checked")
        QTest.mouseMove(self.view.focusProxy(), away)
        self.wait_js("cardStyle('.card-check','opacity')==='0'")
        self.assertEqual(self.js("return cardStyle('.card-type','opacity');"), '1')
        self.js("location.hash='#browse';")
        self.wait_js("document.body.classList.contains('browsing') && groupCard()?.querySelector('.roam-preview-box') && !groupCard().querySelector('.group-count')")
        self.js("document.querySelector('#grid-view').click();")
        self.wait_js("groupCard()?.closest('.roam') && !groupCard().querySelector('.group-count')")
        self.assertEqual(self.js("return cardStyle('.card-type','opacity');"), '0')
        self.js("groupCard().querySelector('.card-check').click();document.activeElement.blur()")
        QTest.mouseMove(self.view.focusProxy(), QPoint(14,14))
        self.wait_js("groupCard().querySelector('.card-check').checked && !groupCard().matches(':hover') && cardStyle('.card-check','opacity')==='1'")
        self.js("groupCard().querySelector('.card-preview').click();")
        self.wait_js("document.querySelector('#group-browser').open")

    def test_default_trash_and_native_restore_refresh_open_library(self):
        source = paths.MEDIA_DIR / 'recycle-roundtrip.png'
        Image.new('RGB', (30, 40), '#80a090').save(source)
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, 'image', source.stat().st_size)
        self.addCleanup(self.db.delete_media, mid)
        parked = paths.DATA_DIR / 'simulated-native-recycle-bin.png'
        card = f'.media-card[data-id="{mid}"]'
        self.js("document.querySelector('#refresh').click()")
        self.wait_js(f"document.querySelector('{card}')")
        self.js(f"document.querySelector('{card} .card-check').click();document.querySelector('#remove-selected').click()")
        self.wait_js("document.querySelector('#remove-mode')?.value==='trash'")
        with patch('src.recovery.QFile') as native:
            native.return_value.moveToTrash.side_effect = lambda: bool(source.rename(parked))
            self.js("document.querySelector('#modal-submit').click()")
            self.wait_js(f"!document.querySelector('#modal').open && !document.querySelector('{card}')")
        self.assertTrue(parked.is_file())
        parked.rename(source)
        self.wait_js(f"document.querySelector('{card}')", timeout=14)
        self.assertFalse(self.db.get_media(mid)['missing'])
        self.js(f"""document.querySelector('[data-select="{self.gid}"]').click();document.querySelector('#remove-selected').click()""")
        self.wait_js("document.querySelector('#remove-mode')?.value==='record'")
        self.assertFalse(self.js("return !!document.querySelector('#remove-mode option[value=trash]')"))

    def test_small_group_previews_fill_the_card_in_both_themes(self):
        groups={}
        for count in range(5):
            members=[]
            for index in range(count):
                source=paths.MEDIA_DIR/f'adaptive-{count}-{index}.png'
                Image.new('RGB',(80,120),(40+index*50,80+count*25,120)).save(source)
                mid=self.db.insert_media(source.name,paths.to_rel(source),source.name,'image',source.stat().st_size,80,120)
                self.addCleanup(self.db.delete_media,mid)
                generate_thumbnail(source,'image',mid)
                members.append(mid)
            gid=self.db.create_group(f'Adaptive preview {count}',members)
            self.addCleanup(self.db.delete_group,gid)
            groups[count]=gid
        self.js("const input=document.querySelector('#search');input.value='Adaptive preview';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.wait_js(f"document.querySelector('.media-card[data-id=\"{groups[0]}\"]') && document.querySelectorAll('.media-card').length===5")
        for dark,width in ((False,1280),(True,700)):
            self.view.resize(width,800)
            self.wait_js(f'window.innerWidth==={width}')
            self.js(f"document.body.classList.toggle('dark',{json.dumps(dark)});")
            self.wait_js("[...document.querySelectorAll('.group-montage img')].every(img=>img.complete&&img.naturalWidth>0)")
            for count,gid in groups.items():
                boxes=self.js(f"const card=document.querySelector('.media-card[data-id=\"{gid}\"]'),m=card.querySelector('.group-montage');if(!m)return null;const r=m.getBoundingClientRect();return {{area:r.width*r.height,gap:parseFloat(getComputedStyle(m).gap),width:r.width,height:r.height,children:[...m.children].map(c=>{{const b=c.getBoundingClientRect();return {{x:b.x-r.x,y:b.y-r.y,w:b.width,h:b.height}};}})}};")
                if not count:
                    self.assertIsNone(boxes)
                    continue
                self.assertEqual(len(boxes['children']),count)
                gap=boxes['gap']
                occupied=sum(b['w']*b['h'] for b in boxes['children'])
                self.assertLess(boxes['area']-occupied,gap*(boxes['width']+boxes['height'])+3)
                for box in boxes['children']:
                    self.assertGreater(box['w'],0)
                    self.assertGreater(box['h'],0)
                if count==2:
                    self.assertAlmostEqual(boxes['children'][0]['h'],boxes['height'],delta=1)
                if count==3:
                    self.assertAlmostEqual(boxes['children'][0]['h'],boxes['height'],delta=1)
                    self.assertGreater(boxes['children'][2]['y'],0)
            if os.environ.get('MFM_TEST_PREVIEW_DIR'):
                from pathlib import Path
                QTest.qWait(250)
                self.view.grab().save(str(Path(os.environ['MFM_TEST_PREVIEW_DIR'])/f'adaptive-groups-{dark}.png'))

    def test_tag_and_author_search_preserve_composition_focus_and_input_node(self):
        tag=self.db.get_or_create_tag('中文输入标签')
        author=self.db.get_or_create_author('中文输入作者')
        self.addCleanup(self.db.delete_tag,tag)
        self.addCleanup(self.db.delete_author,author)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tag}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('#tag-search')")
        for selector,rows,category,text in (
            ('#tag-search','[data-tag-row]',None,'中文输入标签'),
            ('#author-manager-search','.compact-author-row','authors','中文输入作者'),
        ):
            if category:
                self.js("document.querySelector('[data-category=authors]').click();")
            self.wait_js(f"document.querySelector('{selector}')")
            before=self.js(f"window.imeInput=document.querySelector('{selector}');imeInput.focus();imeInput.dispatchEvent(new CompositionEvent('compositionstart',{{bubbles:true}}));return document.querySelectorAll('{rows}').length;")
            for value,composing in (('z',True),('zhong',False),('中文',True)):
                state=self.js(f"imeInput.value={json.dumps(value)};imeInput.dispatchEvent(new InputEvent('input',{{bubbles:true,isComposing:{json.dumps(composing)}}}));return [imeInput===document.querySelector('{selector}'),document.activeElement===imeInput,document.querySelectorAll('{rows}').length];")
                self.assertEqual(state,[True,True,before])
            state=self.js(f"imeInput.value={json.dumps(text)};imeInput.setSelectionRange(2,2);imeInput.dispatchEvent(new CompositionEvent('compositionend',{{bubbles:true,data:{json.dumps(text)}}}));imeInput.dispatchEvent(new InputEvent('input',{{bubbles:true}}));return [imeInput===document.querySelector('{selector}'),document.activeElement===imeInput,imeInput.selectionStart,document.querySelectorAll('{rows}').length];")
            self.assertEqual(state,[True,True,2,1])
            self.js("imeInput.value='';imeInput.dispatchEvent(new InputEvent('input',{bubbles:true}));")
            self.assertTrue(self.js(f"return imeInput===document.querySelector('{selector}') && document.activeElement===imeInput;"))

    def test_explicit_tag_merge_in_manager_keeps_both_sets_of_works(self):
        cid=self.db.get_or_create_category('Explicit merge category')
        self.addCleanup(self.db.delete_category,cid)
        main=self.db.get_or_create_tag('Explicit manager keep',cid)
        source=self.db.get_or_create_tag('Explicit manager source')
        for tid in (main,source):self.addCleanup(self.db.delete_tag,tid)
        self.db.add_tags_to_medias([self.single],[main],auto=True)
        self.db.add_tags_to_medias([self.single,self.members[0]],[source])
        self.db.add_tags_to_medias([self.members[1]],[main])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{main}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('#tag-search')")
        self.js(f"const input=document.querySelector('#tag-search');input.value='Explicit manager source';input.dispatchEvent(new InputEvent('input',{{bubbles:true}}));document.querySelector('[data-select-tag=\"{source}\"]').click();document.querySelector('[data-tag-action=merge]').click();")
        self.wait_js("document.querySelector('#tag-merge-target')")
        self.js("document.querySelector('#tag-merge-target + .select-control button').click();")
        self.wait_js("document.querySelector('.select-popup input')")
        for key in ('ArrowDown','Enter','Escape'):
            self.assertEqual(self.js(f"const input=document.querySelector('.select-popup input'),event=new KeyboardEvent('keydown',{{key:'{key}',isComposing:true,bubbles:true,cancelable:true}});input.dispatchEvent(event);return [event.defaultPrevented,!!document.querySelector('.select-popup'),document.querySelector('#tag-merge-target').value];"),[False,True,''])
        self.js("document.querySelector('.select-popup input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("document.querySelector('#modal-error').textContent.includes('请选择')")
        self.js("document.querySelector('#modal-cancel').click();")
        self.assertIsNotNone(self.db.get_tag(source))
        self.js(f"document.querySelector('[data-tag-action=merge]').click();const select=document.querySelector('#tag-merge-target');select.value='{main}';select.dispatchEvent(new Event('change',{{bubbles:true}}));")
        self.assertIn('Explicit manager keep',self.js("return document.querySelector('#tag-merge-preview').textContent;"))
        self.assertIsNotNone(self.db.get_tag(source))
        if os.environ.get('MFM_TEST_PREVIEW_DIR'):
            from pathlib import Path
            QTest.qWait(100)
            self.view.grab().save(str(Path(os.environ['MFM_TEST_PREVIEW_DIR'])/'tag-merge-confirmation.png'))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.assertIsNone(self.db.get_tag(source))
        self.assertEqual(self.db.get_tag(main)['category_id'],cid)
        for mid in (self.single,self.members[0],self.members[1],self.gid):
            self.assertIn(main,self.db.get_tag_ids_for_media(mid))
        self.assertEqual(dict(self.db.annotation_snapshot([self.single])[self.single]['tags'])[main],0)

    def test_explicit_merge_of_same_named_tags_across_categories(self):
        categories=[self.db.get_or_create_category(name) for name in ('Keep same name','Merge same name')]
        for cid in categories:self.addCleanup(self.db.delete_category,cid)
        main,source=[self.db.get_or_create_tag('Same name merge',cid) for cid in categories]
        for tid in (main,source):self.addCleanup(self.db.delete_tag,tid)
        self.db.add_tags_to_medias([self.single],[main])
        self.db.add_tags_to_medias([self.members[0]],[source])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{main}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('#tag-search')")
        self.js(f"const input=document.querySelector('#tag-search');input.value='Same name merge';input.dispatchEvent(new InputEvent('input',{{bubbles:true}}));document.querySelector('[data-select-tag=\"{source}\"]').click();document.querySelector('[data-tag-action=merge]').click();const select=document.querySelector('#tag-merge-target');select.value='{main}';select.dispatchEvent(new Event('change',{{bubbles:true}}));document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.assertIsNone(self.db.get_tag(source))
        self.assertEqual(self.db.get_tag(main)['category_id'],categories[0])
        for mid in (self.single,self.members[0]):self.assertIn(main,self.db.get_tag_ids_for_media(mid))

    def test_explicit_tag_merge_in_editor_stages_cancels_and_saves(self):
        main=self.db.get_or_create_tag('Explicit editor keep')
        source=self.db.get_or_create_tag('Explicit editor source')
        for tid in (main,source):self.addCleanup(self.db.delete_tag,tid)
        self.db.add_tags_to_medias([self.single,self.members[0]],[source])
        self.db.add_tags_to_medias([self.members[1]],[main])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{main}\"]')")
        for save in (False,True):
            self.open_editor()
            self.editor_tag_search('Explicit editor source')
            self.js(f"document.querySelector('[data-editor=tag-merge]').click();const select=document.querySelector('#tag-merge-target');select.value='t{main}';select.dispatchEvent(new Event('change',{{bubbles:true}}));document.querySelector('#modal-submit').click();")
            self.wait_js("!document.querySelector('#modal').open")
            self.assertIsNotNone(self.db.get_tag(source))
            if not save:
                self.js("document.querySelector('[data-editor=cancel]').click();")
                self.answer_dialog()
            else:
                self.js("document.querySelector('#editor-save').click();")
                self.wait_js("document.querySelector('.edit-diff')")
                self.assertIn('Explicit editor source',self.js("return document.querySelector('.edit-diff').textContent;"))
                self.js("document.querySelector('#modal-submit').click();")
            self.wait_js("!location.hash.startsWith('#edit')")
        self.assertIsNone(self.db.get_tag(source))
        for mid in (self.single,self.members[0],self.members[1],self.gid):
            self.assertIn(main,self.db.get_tag_ids_for_media(mid))

    def test_multi_tag_merge_can_keep_selected_or_create_new_tag(self):
        for create_new in (False,True):
            names=[f'Multi merge {create_new} {i}' for i in range(3)]
            tids=[self.db.get_or_create_tag(n) for n in names]
            for tid in tids:self.addCleanup(self.db.delete_tag,tid)
            for mid,tid in zip([self.single,*self.members[:2]],tids):self.db.add_tags_to_medias([mid],[tid])
            self.js("document.querySelector('#refresh').click();")
            self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tids[0]}\"]')")
            self.js("document.querySelector('[data-route=manage]').click();")
            self.wait_js("document.querySelector('#tag-search')")
            self.js("document.querySelector('[data-tag-action=clear]').click();")
            self.js(f"const input=document.querySelector('#tag-search');input.value='Multi merge {create_new}';input.dispatchEvent(new InputEvent('input',{{bubbles:true}}));")
            for tid in tids:self.js(f"document.querySelector('[data-select-tag=\"{tid}\"]').click();")
            self.assertFalse(self.js("return document.querySelector('[data-tag-action=merge]').disabled;"))
            for cancel in ((True,False) if create_new else (False,)):
                self.js("document.querySelector('[data-tag-action=merge]').click();")
                self.wait_js("document.querySelector('#tag-merge-target')")
                options=self.js("return [...document.querySelector('#tag-merge-target').options].map(o=>o.value).filter(Boolean);")
                self.assertEqual(set(options),set(map(str,tids)))
                if create_new:
                    self.js("document.querySelector('[name=tag-merge-mode][value=new]').click();const input=document.querySelector('#tag-merge-name');input.value='Combined multi tag';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#tag-merge-category').value='New merge category';")
                    self.assertIsNone(self.db.find_tag('Combined multi tag',None))
                    self.assertNotIn('New merge category',[r['name'] for r in self.db.list_categories()])
                else:
                    self.js(f"const select=document.querySelector('#tag-merge-target');select.value='{tids[1]}';select.dispatchEvent(new Event('change',{{bubbles:true}}));")
                if cancel:
                    self.js("document.querySelector('#modal-cancel').click();")
                    self.answer_dialog()
                    self.wait_js("!document.querySelector('#modal').open")
                    self.assertTrue(all(self.db.get_tag(tid) for tid in tids))
                    continue
                self.js("document.querySelector('#modal-submit').click();")
                self.wait_js("!document.querySelector('#modal').open")
            if create_new:
                tag=next(t for t in self.db.web_taxonomy()[0] if t['name']=='Combined multi tag')
                main=tag['id'];self.addCleanup(self.db.delete_tag,main)
                cid=self.db.get_tag(main)['category_id'];self.addCleanup(self.db.delete_category,cid)
                self.assertEqual(tag['category_name'],'New merge category')
            else:main=tids[1]
            for mid in (self.single,*self.members[:2]):self.assertIn(main,self.db.get_tag_ids_for_media(mid))
            self.assertTrue(all(self.db.get_tag(tid) is None for tid in tids if tid!=main))
            self.assertEqual(self.db.find_tag(names[0],None)['id'],main)
            self.js("document.querySelector('[data-route=library]').click();")
            self.wait_js("document.querySelectorAll('.media-card').length===5")

    def test_editor_merge_search_accepts_real_pointer_focus_and_selection(self):
        source=self.db.get_or_create_tag('Pointer merge source')
        self.addCleanup(self.db.delete_tag,source)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{source}\"]')")
        self.open_editor();self.editor_tag_search('Pointer merge source')
        self.js("document.querySelector('[data-editor=tag-merge]').click();")
        self.wait_js("document.querySelector('#tag-merge-target + .select-control button')")
        self.pointer_click('#tag-merge-target + .select-control button')
        self.wait_js("document.querySelector('.select-popup input')")
        self.pointer_click('.select-popup input')
        self.wait_js("document.activeElement===document.querySelector('.select-popup input')")
        QTest.keyClicks(self.view.focusProxy(),'Tag 007')
        self.wait_js("document.querySelectorAll('.select-popup [role=option]').length===1")
        self.assertTrue(self.js("return !!document.querySelector('#modal .select-popup');"))
        self.pointer_click('.select-popup [role=option]')
        self.wait_js(f"document.querySelector('#tag-merge-target').value==='t{self.tags[7]}' && !document.querySelector('.select-popup')")
        self.assertTrue(self.js("return document.querySelector('#modal').open;"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.assertIsNotNone(self.db.get_tag(source))
        self.js("document.querySelector('[data-editor=cancel]').click();")
        self.answer_dialog()
        self.wait_js("!location.hash.startsWith('#edit')")

    def test_merge_choices_show_before_and_after_on_desktop_and_mobile(self):
        names=['说明原标签甲','说明原标签乙']
        tids=[self.db.get_or_create_tag(name) for name in names]
        for tid in tids:self.addCleanup(self.db.delete_tag,tid)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tids[0]}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('#tag-search')")
        self.js("document.querySelector('[data-tag-action=clear]').click();const input=document.querySelector('#tag-search');input.value='说明原标签';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        for tid in tids:self.js(f"document.querySelector('[data-select-tag=\"{tid}\"]').click();")
        for dark,width in ((False,1280),(True,390)):
            self.view.resize(width,800)
            self.wait_js(f'window.innerWidth==={width}')
            self.js(f"document.body.classList.toggle('dark',{json.dumps(dark)});document.querySelector('[data-tag-action=merge]').click();")
            self.wait_js("document.querySelectorAll('.tag-merge-choice').length===2")
            self.assertFalse(self.js("return document.querySelector('#tag-merge-new').hidden===false;"))
            self.pointer_click('[name=tag-merge-mode][value=new]')
            self.wait_js("!document.querySelector('#tag-merge-new').hidden && document.querySelector('#tag-merge-existing').hidden")
            self.js("const input=document.querySelector('#tag-merge-name');input.value='说明合并后的标签';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
            preview=self.js("return document.querySelector('#tag-merge-preview').textContent;")
            for name in [*names,'说明合并后的标签']:self.assertIn(name,preview)
            self.assertNotIn('所有作品',preview)
            self.assertIn('所有作品',self.js("return document.querySelector('#modal-title .help-tip').dataset.help;"))
            self.assertEqual(self.js("return document.querySelectorAll('.tag-merge-equation .tag-merge-label').length;"),3)
            self.assertTrue(self.js("const dialog=document.querySelector('#modal');return dialog.scrollWidth<=dialog.clientWidth+1;"))
            self.assertTrue(all(self.db.get_tag(tid) for tid in tids))
            self.assertIsNone(self.db.find_tag('说明合并后的标签',None))
            if os.environ.get('MFM_TEST_PREVIEW_DIR'):
                from pathlib import Path
                QTest.qWait(500)
                self.view.grab().save(str(Path(os.environ['MFM_TEST_PREVIEW_DIR'])/f'merge-explanation-{dark}.png'))
            self.js(f"document.querySelector('[name=tag-merge-mode][value=existing]').click();const select=document.querySelector('#tag-merge-target');select.value='{tids[0]}';select.dispatchEvent(new Event('change',{{bubbles:true}}));")
            self.assertNotIn('说明合并后的标签',self.js("return document.querySelector('.tag-merge-equation').textContent;"))
            self.assertEqual(self.js("return document.querySelector('.tag-merge-equation > .tag-merge-label strong').textContent;"),names[0])
            self.js("document.querySelector('#modal-cancel').click();")
            self.answer_dialog()
            self.wait_js("!document.querySelector('#modal').open")

    def test_help_tooltip_supports_hover_focus_escape_and_modal_cleanup(self):
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('[data-tag-action=merge]')")
        self.js(f"document.querySelector('[data-select-tag=\"{self.tags[0]}\"]').click();document.querySelector('[data-tag-action=merge]').click();")
        self.wait_js("document.querySelector('.tag-merge-choice .help-tip')")
        self.assertFalse(self.js("return !!document.querySelector('.help-tooltip');"))
        selector='.tag-merge-choice:nth-child(2) .help-tip'
        x,y=self.js(f"const r=document.querySelector('{selector}').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];")
        QTest.mouseMove(self.view.focusProxy(),QPoint(round(x),round(y)))
        self.wait_js("document.querySelector('#modal .help-tooltip')?.textContent.includes('原有作品')")
        self.pointer_click(selector)
        self.assertEqual(self.js("return document.querySelector('[name=tag-merge-mode]:checked').value;"),'existing')
        self.assertTrue(self.js("const tip=document.querySelector('.help-tooltip');return tip.getAttribute('role')==='tooltip' && document.querySelector('.help-tip[aria-describedby=\"'+tip.id+'\"]').getAttribute('aria-expanded')==='true';"))
        link_background = "return getComputedStyle(document.querySelector('.help-guide-link')).backgroundColor"
        self.assertEqual(self.js(link_background), 'rgba(0, 0, 0, 0)')
        x,y=self.js("const r=document.querySelector('.help-guide-link').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]")
        QTest.mouseMove(self.view.focusProxy(), QPoint(round(x),round(y)))
        self.wait_js("document.querySelector('.help-guide-link:hover')")
        self.assertEqual(self.js(link_background), 'rgba(0, 0, 0, 0)')
        QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_Tab)
        self.wait_js("document.activeElement.matches('.help-guide-link')")
        self.assertEqual(self.js(link_background), 'rgba(0, 0, 0, 0)')
        opened=[]
        self.page.newWindowRequested.connect(lambda request: opened.append(request.requestedUrl().toString()))
        QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_Return)
        deadline=time.monotonic()+3
        while not opened and time.monotonic()<deadline:
            QTest.qWait(20)
        self.assertEqual(opened,[self.url+'guide.html#merge'])
        self.assertEqual(self.js("return document.querySelector('[name=tag-merge-mode]:checked').value;"),'existing')
        QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_Escape)
        self.wait_js("!document.querySelector('.help-tooltip')")
        self.assertTrue(self.js(f"return document.activeElement===document.querySelector('{selector}');"))
        self.assertTrue(self.js("return document.querySelector('#modal').open;"))
        self.js("document.querySelector('#modal-close').focus();document.querySelector('#modal-title .help-tip').focus({preventScroll:true});")
        self.wait_js("document.querySelector('.help-tooltip')?.textContent.includes('同类名称')")
        self.js("document.querySelector('#modal-cancel').click();")
        self.wait_js("!document.querySelector('#modal').open && !document.querySelector('.help-tooltip')")
        self.assertIsNotNone(self.db.get_tag(self.tags[0]))

    def test_storage_mode_label_and_help_stay_together(self):
        self.js("document.querySelector('[data-route=settings]').click();")
        self.wait_js("document.querySelector('#storage-mode + .select-control .select-trigger')")
        for width, zoom in ((1280, 1), (1440, 1.5), (390, 1)):
            with self.subTest(width=width, zoom=zoom):
                self.view.resize(width, 800)
                self.page.setZoomFactor(zoom)
                self.wait_js(f"window.innerWidth === {round(width/zoom)}")
                self.js("""window.storageLayoutReady = false;
                    document.querySelector('label[for="storage-mode"]').scrollIntoView({block: 'center'});
                    requestAnimationFrame(() => requestAnimationFrame(() => window.storageLayoutReady = true));""")
                self.wait_js("window.storageLayoutReady")
                geometry = self.js("""
                    const label = document.querySelector('label[for="storage-mode"]');
                    const text = document.createRange();
                    text.selectNodeContents(label);
                    const lines = text.getClientRects();
                    const tip = label.parentElement.querySelector('.help-tip');
                    const box = tip.getBoundingClientRect();
                    const x = box.left + box.width / 2, y = box.top + box.height / 2;
                    const select = document.querySelector('#storage-mode + .select-control').getBoundingClientRect();
                    return {lines: lines.length, gap: box.left - lines[0].right,
                            aligned: y >= lines[0].top && y <= lines[0].bottom,
                            clear: box.right <= select.left || box.bottom <= select.top,
                            hit: document.elementFromPoint(x, y) === tip, x, y};
                """)
                self.assertEqual(geometry['lines'], 1, geometry)
                self.assertTrue(0 <= geometry['gap'] <= 8, geometry)
                self.assertTrue(geometry['aligned'] and geometry['clear'] and geometry['hit'], geometry)
                point = QPoint(round(geometry['x'] * zoom), round(geometry['y'] * zoom))
                QTest.mouseClick(self.view.focusProxy(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, point)
                self.wait_js("document.querySelector('.help-tooltip')?.textContent.includes('无损压缩')")
                QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Escape)
                self.wait_js("!document.querySelector('.help-tooltip')")

    def test_help_on_filters_settings_and_editor_does_not_trigger_actions(self):
        self.js("document.querySelector('#filters-toggle').click();")
        self.assertEqual(self.js("return document.querySelectorAll('#filters .help-tip').length;"),3)
        self.js("document.querySelector('#filter-mode').closest('label').querySelector('.help-tip').click();")
        self.wait_js("document.querySelector('.help-tooltip')?.textContent.includes('任一')")
        self.assertEqual(self.js("return document.querySelector('#filter-mode').value;"),'all')
        self.js("document.querySelector('[data-route=settings]').click();")
        self.wait_js("document.querySelector('[data-action=export-config]')")
        before=len(self.service.get('/api/tasks',{})['items'])
        self.view.resize(390,800);self.wait_js('window.innerWidth===390')
        self.js("document.querySelector('[data-action=export-config]').parentElement.querySelector('.help-tip').scrollIntoView({block:'center'});")
        QTest.qWait(50)
        self.pointer_click('[data-action=export-config] + .help-anchor .help-tip')
        self.wait_js("document.querySelector('.help-tooltip')?.textContent.includes('不包含原媒体')")
        self.assertTrue(self.js("const r=document.querySelector('.help-tooltip').getBoundingClientRect();return r.left>=0&&r.right<=innerWidth&&r.top>=0&&r.bottom<=innerHeight;"))
        self.assertEqual(len(self.service.get('/api/tasks',{})['items']),before)
        self.assertFalse(self.js("return document.querySelector('#modal').open;"))
        self.view.resize(1280,800);self.wait_js('window.innerWidth===1280')
        self.js("document.querySelector('[data-route=library]').click();")
        self.wait_js("!document.querySelector('#library-view').hidden && document.querySelectorAll('.media-card').length===5")
        self.open_editor()
        self.js("document.querySelector('.editor-tag-settings summary .help-tip').scrollIntoView({block:'center'});")
        QTest.qWait(50)
        self.pointer_click('.editor-tag-settings summary .help-tip')
        self.wait_js("document.querySelector('.help-tooltip')?.textContent.includes('所有使用该标签')")
        self.assertFalse(self.js("return document.querySelector('.editor-tag-settings').open;"))
        self.js("document.querySelector('[data-editor=cancel]').click();")
        self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('.help-tooltip')")

    def test_editor_action_help_is_in_dialog_titles_and_does_not_shift_layout(self):
        self.open_editor()
        self.assertEqual(self.js("return document.querySelectorAll('.editor-tag-settings .compact-toolbar .help-tip').length;"),0)
        tag=self.js("return Number(document.querySelector('#editor-setting-tag').value.slice(1));")
        for action,explanation in (('tag-merge','所有作品'),('tag-aliases','不区分大小写'),('tag-delete','全部作品')):
            self.js(f"document.querySelector('[data-editor={action}]').click();")
            self.wait_js("document.querySelector('#modal-title .help-tip')")
            self.assertEqual(self.js("return document.querySelectorAll('#modal-title .help-tip').length;"),1)
            self.assertIn(explanation,self.js("return document.querySelector('#modal-title .help-tip').dataset.help;"))
            self.assertFalse(self.js("return !!document.querySelector('.help-tooltip');"))
            self.js("document.querySelector('#modal-title .help-tip').focus({preventScroll:true});")
            self.wait_js("document.querySelector('#modal .help-tooltip')")
            self.assertIsNotNone(self.db.get_tag(tag))
            self.js("document.querySelector('#modal-cancel').click();")
            self.wait_js("!document.querySelector('#modal').open && !document.querySelector('.help-tooltip')")
        self.assertLessEqual(self.js("return document.querySelector('#editor-page .help-tip').getBoundingClientRect().width;"),12)
        before=self.js("window.measuredControls=[...document.querySelectorAll('#editor-page input,#editor-page textarea,#editor-page .select-control,#editor-page [data-editor]')].filter(n=>n.getClientRects().length);return measuredControls.map(n=>{const r=n.getBoundingClientRect();return [r.x,r.y,r.width,r.height]});")
        self.js("document.querySelectorAll('#editor-page .help-anchor').forEach(n=>n.remove());")
        after=self.js("return measuredControls.map(n=>{const r=n.getBoundingClientRect();return [r.x,r.y,r.width,r.height]});")
        self.assertEqual(len(before),len(after))
        for original,current in zip(before,after):
            for a,b in zip(original,current):self.assertAlmostEqual(a,b,delta=.5)

    def test_group_editor_lists_members_and_saves_drafts_across_pages(self):
        inherited=self.db.get_or_create_tag('Group editing inherited flag')
        self.addCleanup(self.db.delete_tag,inherited)
        self.db.add_tags_to_medias([self.members[0]],[inherited],auto=True)
        before={mid:self.db.get_media(mid)['alias'] for mid in (self.members[0],self.members[40])}
        for mid,value in before.items():self.addCleanup(self.db.set_alias,mid,value)
        self.js(f"document.querySelector('[data-open=\"{self.gid}\"]').click();")
        self.wait_js("document.querySelector('#group-browser').open && document.querySelector('[data-group-action=info]')")
        total=sum(self.db.get_media(mid)['file_size'] for mid in self.members)
        self.assertGreater(total,1024)
        expected=f'{total/1024:.0f} KB'
        self.assertIn(expected,self.js("return document.querySelector('.group-toolbar').textContent;"))
        self.js("document.querySelector('[data-group-mode=double]').click();")
        self.wait_js("document.querySelector('.double-pages')")
        self.js("document.querySelector('[data-group-action=zoom-in]').click();document.querySelector('[data-group-action=next]').click();")
        self.wait_js("document.querySelector('.reader-pagination').textContent.includes('3–4 / 65')")
        self.js("document.querySelector('[data-group-action=info]').click();")
        self.wait_js("document.querySelector('#detail').open")
        self.assertEqual(self.js("return [...document.querySelectorAll('.detail-meta dt')].find(n=>n.textContent==='成员文件总大小').nextElementSibling.textContent;"),expected)
        self.js("document.querySelector('[data-action=edit-detail]').click();")
        self.wait_js("location.hash.startsWith('#edit') && document.querySelectorAll('.editor-item').length===31")
        self.js("document.querySelector('#editor-tag-query').focus()")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js("document.querySelector('#editor-tag-pages .page-count').textContent==='2 / 3'")
        self.assertEqual(self.js("return document.querySelector('#editor-list-pages .page-count').textContent"), '1 / 3')
        self.assertEqual(self.js("return document.querySelector('.editor-item.active').dataset.mediaId;"),str(self.gid))
        for page,mid,label in ((0,self.members[0],'Group first draft'),(1,self.members[40],'Group later draft')):
            if page:
                self.js("document.querySelector('.editor-item.active').focus()")
                QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
                self.wait_js(f"document.querySelector('.editor-item[data-media-id=\"{mid}\"]')")
            self.js(f"document.querySelector('.editor-item[data-media-id=\"{mid}\"]').click();const input=document.querySelector('[data-field=alias]');input.value='{label}';input.dispatchEvent(new InputEvent('input',{{bubbles:true}}));")
            self.assertEqual(self.db.get_media(mid)['alias'],before[mid])
        self.js("document.querySelector('#editor-list-pages [aria-label=上一页]').click();")
        self.wait_js(f"document.querySelector('.editor-item[data-media-id=\"{self.members[0]}\"]')")
        self.js(f"document.querySelector('.editor-item[data-media-id=\"{self.members[0]}\"]').click();")
        self.assertEqual(self.js("return document.querySelector('[data-field=alias]').value;"),'Group first draft')
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('.edit-diff')")
        for label in ('Group first draft','Group later draft'):self.assertIn(label,self.js("return document.querySelector('.edit-diff').textContent;"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && document.querySelector('#group-browser').open")
        self.wait_js("document.querySelector('.double-pages') && document.querySelector('#reader-zoom').value==='110%' && document.querySelector('.reader-pagination').textContent.includes('3–4 / 65')")
        self.assertEqual(self.db.get_media(self.members[40])['alias'],'Group later draft')
        self.assertEqual(dict(self.db.annotation_snapshot([self.members[0]])[self.members[0]]['tags'])[inherited],1)

    def test_group_member_removal_is_staged_across_pages(self):
        mid = self.members[0]
        self.addCleanup(self.db.set_group_items, self.gid, list(self.members))
        self.js(f"location.hash='#edit?ids={mid}';")
        control = '[data-editor=detach-member]'
        self.wait_js(f"document.querySelector('{control}')")
        self.js(f"document.querySelector('{control}').click();")
        self.assertEqual(self.js(f"return document.querySelector('{control}').textContent;"), "撤销移出")
        self.js(f"document.querySelector('{control}').click();")
        self.assertFalse(self.js("return !!document.querySelector('.member-pending');"))
        self.js(f"document.querySelector('{control}').click();document.querySelector('#editor-list-pages [aria-label=下一页]').click();")
        self.wait_js(f"document.querySelector('.editor-item[data-media-id=\"{self.members[30]}\"]')")
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('.edit-diff')?.textContent.includes('从组中移出')")
        self.assertEqual(self.db.get_media(mid)['group_id'], self.gid)
        self.js("document.querySelector('#modal-cancel').click();document.querySelector('[data-editor=cancel]').click();")
        self.answer_dialog()
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertEqual(self.db.get_group_media_ids(self.gid), self.members)
        self.js(f"location.hash='#edit?ids={mid},{self.single}';")
        self.wait_js(f"document.querySelector('{control}')")
        self.js(f"document.querySelector('{control}').click();document.querySelector('[data-editor=item][data-index=\"1\"]').click();")
        self.assertFalse(self.js(f"return !!document.querySelector('{control}');"))
        self.js("document.querySelector('#editor-save').click();document.querySelector('#modal-submit').click();")
        self.wait_js("document.body.dataset.page==='library' && !location.hash.startsWith('#edit')")
        self.assertEqual(self.db.get_group_media_ids(self.gid), self.members[1:])
        self.assertIsNone(self.db.get_media(mid)['group_id'])

    def test_group_editor_new_merge_target_survives_loading_another_page(self):
        source=self.db.get_or_create_tag('Group new target source')
        self.addCleanup(self.db.delete_tag,source)
        self.db.add_tags_to_medias([self.members[0],self.members[40]],[source])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{source}\"]')")
        self.js(f"location.hash='#edit?ids={self.gid}';")
        self.wait_js("document.querySelectorAll('.editor-item').length===31")
        self.editor_tag_search('Group new target source')
        self.js("document.querySelector('[data-editor=tag-merge]').click();document.querySelector('[name=tag-merge-mode][value=new]').click();const name=document.querySelector('#tag-merge-name');name.value='Group combined new';name.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.assertIsNotNone(self.db.get_tag(source))
        self.js("document.querySelector('#editor-list-pages [aria-label=下一页]').click();")
        self.wait_js(f"document.querySelector('.editor-item[data-media-id=\"{self.members[40]}\"]')")
        self.js(f"document.querySelector('.editor-item[data-media-id=\"{self.members[40]}\"]').click();")
        self.assertIn('Group combined new',self.js("return document.querySelector('#editor-current-tags').textContent;"))
        self.assertNotIn('Group new target source',self.js("return document.querySelector('#editor-current-tags').textContent;"))
        self.js("document.querySelector('#editor-new-tag').value='Later member tag';document.querySelector('[data-editor=new-tag]').click()")
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('.edit-diff')")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit')")
        main=self.db.find_tag('Group new target source',None)['id']
        self.addCleanup(self.db.delete_tag,main)
        self.assertEqual(self.db.get_tag(main)['name'],'Group combined new')
        for mid in (self.members[0],self.members[40],self.gid):self.assertIn(main,self.db.get_tag_ids_for_media(mid))
        later=self.db.find_tag('Later member tag',None)['id']
        self.addCleanup(self.db.delete_tag,later)
        self.assertIn(later,self.db.get_tag_ids_for_media(self.members[40]))
        self.assertNotIn(later,self.db.get_tag_ids_for_media(self.members[0]))

    def test_editing_group_member_opens_its_page_and_cancel_keeps_records(self):
        mid=self.members[64];before=self.db.get_media(mid)['notes']
        self.js(f"location.hash='#edit?ids={mid}';")
        self.wait_js("document.querySelectorAll('.editor-item').length===6")
        self.assertEqual(self.js("return document.querySelector('.editor-item.active').dataset.mediaId;"),str(mid))
        self.assertIn('3 / 3',self.js("return document.querySelector('#editor-list-pages').textContent;"))
        self.js("const input=document.querySelector('[data-field=notes]');input.value='Discard group draft';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#editor-list-pages [aria-label=上一页]').click();")
        self.wait_js("document.querySelectorAll('.editor-item').length===31")
        self.js("document.querySelector('[data-editor=cancel]').click();")
        self.answer_dialog()
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertEqual(self.db.get_media(mid)['notes'],before)

    def test_detail_image_opens_lightbox_and_returns_to_detail(self):
        self.js(f"document.querySelector('[data-open=\"{self.single}\"]').click();")
        self.wait_js("document.querySelector('#detail').open")
        self.js("document.querySelector('.detail-image-open img').click();")
        self.wait_js("document.querySelector('#lightbox').open && document.querySelector('#lightbox img').naturalWidth===80")
        self.assertTrue(self.js("return document.querySelector('#detail').open;"))
        self.js("document.querySelector('#lightbox-close').click();")
        self.wait_js("!document.querySelector('#lightbox').open && !document.querySelector('#lightbox-content').children.length")
        self.assertTrue(self.js("return document.querySelector('#detail').open;"))
        self.js("document.querySelector('[data-action=edit-detail]').click();")
        self.wait_js("document.querySelector('.editor-preview img')?.naturalWidth===80")
        self.pointer_click('.editor-preview [data-lightbox]')
        self.wait_js("document.querySelector('#lightbox').open && document.querySelector('#lightbox img')?.naturalWidth===80")

    def test_original_zoom_keeps_pointer_on_image(self):
        path = paths.MEDIA_DIR / 'zoom-test.png'
        Image.new('RGB', (2200, 1600), '#6b8f98').save(path)
        mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, 'image', path.stat().st_size, 2200, 1600)
        self.addCleanup(self.db.delete_media, mid)
        self.js(f"location.hash='library?item={mid}'")
        self.wait_js("document.querySelector('.detail-image-open img')?.naturalWidth===2200")
        self.pointer_click('.detail-image-open img')
        self.wait_js("!!document.querySelector('#lightbox output').value")
        fit = self.js("return document.querySelector('#lightbox img').clientWidth")
        self.pointer_click('[data-image-zoom=actual]')
        self.wait_js("document.querySelector('#lightbox img').clientWidth===2200")
        coords = """const r=document.querySelector('#lightbox img').getBoundingClientRect();
            return [(800-r.left)/r.width,(450-r.top)/r.height]"""
        before = self.js(coords)
        # Qt can intercept native Ctrl+wheel as a QWebEngineView zoom shortcut.
        # Deliver the cancellable DOM gesture to the actual pixel under the cursor.
        def zoom_wheel(delta):
            cancelled = self.js(f"""const event=new WheelEvent('wheel',{{ctrlKey:true,deltaY:{delta},
                clientX:800,clientY:450,bubbles:true,cancelable:true}});
                return !document.elementFromPoint(800,450).dispatchEvent(event)""")
            self.assertTrue(cancelled)
        zoom_wheel(-120)
        self.assertGreater(self.js("return document.querySelector('#lightbox img').clientWidth"), 2200)
        for a, b in zip(before, self.js(coords)):
            self.assertAlmostEqual(a, b, delta=.001)
        zoom_wheel(120)
        self.assertAlmostEqual(self.js("return document.querySelector('#lightbox img').clientWidth"), 2200, delta=1)
        self.assertEqual(self.page.zoomFactor(), 1)
        self.pointer_click('[data-image-zoom=in]')
        self.wait_js("document.querySelector('#lightbox img').clientWidth===2750")
        self.pointer_click('[data-image-zoom=out]')
        self.wait_js("document.querySelector('#lightbox img').clientWidth===2200")
        self.pointer_click('[data-image-zoom=fit]')
        self.wait_js(f"Math.abs(document.querySelector('#lightbox img').clientWidth-{fit})<=2")
        self.view.resize(600, 500)
        self.wait_js("document.querySelector('#lightbox img').clientWidth<=576 && document.querySelector('#lightbox img').clientHeight<=426")

    def test_detail_scroll_stays_in_top_layer_at_both_edges(self):
        self.js("document.querySelector('#media-grid').style.minHeight='2600px';window.scrollTo(0,350);")
        self.wait_js("window.scrollY===350")
        initial_overflow = self.js("return getComputedStyle(document.scrollingElement).overflowY;")
        self.js(f"""document.querySelector('[data-open="{self.gid}"]').click();""")
        self.wait_js("document.querySelector('.vertical-pages')")
        self.js("document.querySelector('[data-group-mode=list]').click();")
        self.wait_js("document.querySelector('.group-table tbody tr')")
        self.js("window.listPane=document.querySelector('.group-content');window.drawer=document.querySelector('#detail');")

        def check_edges(pane, point):
            QTest.mouseMove(self.view.focusProxy(), point)
            for edge, delta in [('0', 120), (f'{pane}.scrollHeight', -120)]:
                position = self.js(f"{pane}.scrollTop={edge};return {pane}.scrollTop;")
                QTest.qWait(350)
                self.wheel(point, delta)
                self.wheel(point, delta)
                self.assertEqual(self.js(f"return [window.scrollY,{pane}.scrollTop];"), [350, position])
                self.wheel(point, -delta)
                self.wait_js(f"{pane}.scrollTop!=={position}")

        check_edges('listPane', QPoint(640, 400))
        group_position = self.js("return listPane.scrollTop;")
        self.js("document.querySelector('[data-group-action=info]').click();")
        self.wait_js("drawer.open && drawer.scrollHeight>drawer.clientHeight")
        check_edges('drawer', QPoint(1100, 400))
        self.wheel(QPoint(640, 400), 120)  # Over the dimmed member list.
        self.assertEqual(self.js("return [window.scrollY,listPane.scrollTop];"), [350, group_position])
        self.pointer_click('[data-action=detail-close]')
        self.wait_js("!drawer.open")
        self.pointer_click('[data-group-action=close]')
        self.wait_js("!document.querySelector('dialog[open]') && !location.hash.includes('item=')")
        self.assertEqual(self.js("return window.scrollY;"), 350)
        self.assertEqual(self.js("return getComputedStyle(document.scrollingElement).overflowY;"), initial_overflow)

    def test_detail_backdrop_dismisses_one_layer_and_guards_edits(self):
        target = self.view.focusProxy()
        def click_background():
            QTest.mouseClick(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(5, 400))

        self.js(f"""document.querySelector('[data-open="{self.gid}"]').click();""")
        self.wait_js("document.querySelector('[data-group-member]')")
        self.js("document.querySelector('[data-group-member]').click();")
        self.wait_js("document.querySelector('#detail').open")
        self.js("document.querySelector('.detail-image-open').click();")
        self.wait_js("document.querySelector('#lightbox img')?.naturalWidth")
        def background_positions():
            return self.js("return [window.scrollY,document.querySelector('.group-content').scrollTop,document.querySelector('#detail').scrollTop];")
        positions = background_positions()
        self.wheel(QPoint(900, 400), -120)
        self.assertEqual(background_positions(), positions)
        self.pointer_click('#lightbox img')
        self.assertTrue(self.js("return document.querySelector('#lightbox').open;"))
        click_background()
        self.wait_js("!document.querySelector('#lightbox').open && !document.querySelector('#lightbox img')")
        self.js("""const a=document.querySelector('#detail-alias');a.value='draft';a.dispatchEvent(new Event('input'));""")
        click_background()  # Decline the discard prompt.
        self.answer_dialog(False)
        self.assertTrue(self.js("return document.querySelector('#detail').open && document.querySelector('#detail-alias').value==='draft';"))
        click_background()
        self.answer_dialog()
        self.wait_js("!document.querySelector('#detail').open && document.querySelector('#group-browser').open")
        click_background()
        self.wait_js("!document.querySelector('#group-browser').open && !location.hash.includes('item=')")
        self.js(f"""document.querySelector('[data-open="{self.single}"]').click();""")
        self.wait_js("document.querySelector('#detail').open")
        click_background()
        self.wait_js("!document.querySelector('#detail').open && !location.hash.includes('item=')")

    def test_page_keys_on_theme_directory_and_in_stacked_viewers(self):
        before = self.db.annotation_snapshot([self.single])
        self.addCleanup(self.db.restore_annotations, before)
        self.db.add_tags_to_medias([self.single], self.tags[:27])
        self.js("location.href='?keyboard#roam?spec='+encodeURIComponent(JSON.stringify({mode:'themes'}))")
        count = "document.querySelector('#roam-home .page-count')?.textContent"
        self.wait_js(f"{count}==='1 / 3'")
        first = self.js("return document.querySelector('.rv-topic').dataset.rtopic")
        self.pointer_click('[data-rsearch] input')
        # Composition and modifier shortcuts must still reach the focused field.
        self.assertTrue(self.js("""const field=document.activeElement;
            return [{isComposing:true},{keyCode:229},{altKey:true},{ctrlKey:true},{shiftKey:true},{metaKey:true}]
              .every(options=>field.dispatchEvent(new KeyboardEvent('keydown',
                {key:'ArrowRight',bubbles:true,cancelable:true,...options})))"""))
        self.assertEqual(self.js(f"return {count}"), '1 / 3')
        def press(key):
            QTest.keyClick(self.view.focusProxy(), key)
        press(Qt.Key.Key_Right)
        self.wait_js(f"{count}==='2 / 3'")
        self.assertNotEqual(self.js("return document.querySelector('.rv-topic').dataset.rtopic"), first)
        self.js("document.activeElement.blur()")
        press(Qt.Key.Key_Right)
        self.wait_js(f"{count}==='3 / 3'")
        press(Qt.Key.Key_Right)
        self.js("document.querySelector('[data-route=authors]').focus()")
        press(Qt.Key.Key_Left)
        self.wait_js(f"{count}==='2 / 3'")
        self.js("""document.body.dispatchEvent(new KeyboardEvent('keydown',
            {key:'ArrowLeft',repeat:true,bubbles:true,cancelable:true}))""")
        self.assertEqual(self.js(f"return {count}"), '2 / 3')

        self.js("document.querySelector('[data-rmode=walk]').click()")
        position = "document.querySelector('.rv-walk-step span')?.textContent"
        self.wait_js(f"{position}==='1 / 5'")
        self.pointer_click('.rv-filter summary')
        press(Qt.Key.Key_Right)
        self.wait_js(f"{position}==='2 / 5'")
        self.js("document.querySelector('.rv-walk-frame').click()")
        ready = "document.querySelector('#roam-reader[open][aria-busy=false]')"
        self.wait_js(ready)
        reader_count = "document.querySelector('.roam-reader-count').textContent"
        self.pointer_click('[data-reader=info]')
        press(Qt.Key.Key_Right)
        self.wait_js(f"{ready} && {reader_count}==='3 / 5'")
        self.assertEqual(self.js(f"return {position}"), '2 / 5')
        self.js("document.querySelector('.roam-reader-stage img').click()")
        self.wait_js("document.querySelector('#lightbox').open")
        press(Qt.Key.Key_Right)
        press(Qt.Key.Key_Escape)
        self.wait_js("!document.querySelector('#lightbox').open")
        self.assertEqual(self.js(f"return {reader_count}"), '3 / 5')
        press(Qt.Key.Key_Escape)
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")
        press(Qt.Key.Key_Left)
        self.wait_js(f"{position}==='1 / 5'")

    def test_page_keys_after_favorite_and_with_native_player_focused(self):
        import wave
        wav = paths.MEDIA_DIR / 'keyboard-audio.wav'
        with wave.open(str(wav), 'wb') as stream:
            stream.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
            stream.writeframes(bytes(16000))
        mid = self.db.insert_media(wav.name, paths.to_rel(wav), wav.name, 'audio',
                                   wav.stat().st_size, imported_at='2099-01-01')
        self.addCleanup(self.db.delete_media, mid)
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'compact'}))")
        self.wait_js("document.querySelector('.rv-compact [data-rindex]')")
        self.js("document.querySelector('.rv-compact [data-rindex]').click()")
        player = "document.querySelector('#roam-reader audio[controls]')"
        self.wait_js(f"{player}?.readyState>=1")
        self.pointer_click('[data-reader=favorite]')
        self.wait_js("document.querySelector('[data-reader=favorite][aria-pressed=true]:enabled')")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        count = "document.querySelector('.roam-reader-count').textContent"
        self.wait_js(f"document.querySelector('#roam-reader[aria-busy=false]') && {count}==='2 / 6'")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Left)
        self.wait_js(f"{player}?.readyState>=1 && {count}==='1 / 6'")
        self.js(f"{player}.focus()")
        self.assertTrue(self.js(f"return document.activeElement==={player}"))
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js(f"document.querySelector('#roam-reader[aria-busy=false]') && {count}==='2 / 6' && !{player}")

    def test_editor_scroll_edges_and_frozen_topbar(self):
        self.stage_import_choice(captured=False)
        self.wait_js("document.querySelector('.editor-options[data-more-below]')")
        self.assertTrue(self.js("""const button=document.querySelector('[data-editor=suspend]');
            const tip=button.parentElement.querySelector('.help-tip').getBoundingClientRect();
            return tip.left===button.getBoundingClientRect().right && tip.right<document.querySelector('[data-editor=cancel]').getBoundingClientRect().left"""))
        self.js("window.scrollTo(0,230);document.querySelector('.editor-options').scrollTop=80")
        self.wait_js("document.querySelector('.editor-options[data-more-above][data-more-below]') && scrollY>100")
        self.assertTrue(self.js("""const bounds=s=>document.querySelector(s).getBoundingClientRect();
            return bounds('.editor-options').top>=bounds('.editor-heading').bottom && bounds('.editor-options').bottom<innerHeight"""))
        self.wait_js("document.querySelector('#editor-page[data-heading-pinned][data-page-below]')")
        self.layout_guide_shot('scrollHints-1')
        self.js("const options=document.querySelector('.editor-options');options.scrollTop=options.scrollHeight")
        self.wait_js("document.querySelector('.editor-options[data-more-above]:not([data-more-below])')")
        self.js("document.querySelector('[data-editor=suspend]').click()")
        self.wait_js("document.body.dataset.page==='library'")
        self.js("location.hash='#roam'")
        self.wait_js("document.querySelector('.rv-home-gallery .rv-work')")
        self.js("document.querySelector('.rv-home-gallery').scrollIntoView()")
        self.wait_js("scrollY>100 && Math.abs(document.querySelector('.topbar').getBoundingClientRect().top)<1")
        self.layout_guide_shot('scrollHints-2','.topbar')
        self.layout_guide_shot('roamOverview-2')

    def test_roam_card_hover_matches_library_cover_zoom(self):
        reduced = self.js("return matchMedia('(prefers-reduced-motion: reduce)').matches")
        self.js("""window.coverScale=selector=>{
            const transform=getComputedStyle(document.querySelector(selector)).transform;
            return transform==='none'?1:new DOMMatrixReadOnly(transform).a;
        };""")

        def hover_cover(selector):
            image = f"document.querySelector({json.dumps(selector)})"
            scale = f"coverScale({json.dumps(selector)})"
            QTest.mouseMove(self.view.focusProxy(), QPoint(5, 5))
            self.wait_js(image)
            self.js(f"{image}.parentElement.scrollIntoView({{block:'center'}})")
            self.wait_js(f"{image}?.naturalWidth > 0 && {scale} === 1")
            bounds = f"{image}.parentElement.getBoundingClientRect()"
            coordinates = f"const r={bounds};return [r.x,r.y,r.width,r.height];"
            x, y, width, height = before = self.js(coordinates)
            QTest.mouseMove(self.view.focusProxy(), QPoint(round(x + width/2), round(y + height/2)))
            self.wait_js(f"{image}.closest('.rv-card,.media-card').matches(':hover')")
            if reduced:
                self.assertEqual(self.js(f"return [{scale}, {image}.getAnimations().length]"), [1, 0])
            else:
                self.wait_js(f"{scale} > 1 && {image}.getAnimations().length === 0")
            zoom = self.js(f"return {scale};")
            self.assertEqual(self.js(coordinates), before)
            QTest.mouseMove(self.view.focusProxy(), QPoint(5, 5))
            self.wait_js(f"{scale} === 1")
            return zoom

        library_zoom = hover_cover(f'.media-card[data-id="{self.single}"] .card-preview > img')
        self.js("location.hash='#roam';")
        self.wait_js("document.querySelector('.rv-gallery.rv-packed .rv-work') && !document.querySelector('#rv-content[aria-busy=true]')")
        for selector in ('.rv-feature .rv-picture > img', '.rv-gallery .rv-work .rv-picture > img'):
            with self.subTest(selector=selector):
                self.assertEqual(hover_cover(selector), library_zoom)
        for mode, selector in (('time', '.rv-day .rv-work img'), ('compact', '.rv-compact .rv-work img')):
            with self.subTest(mode=mode):
                self.js(f"document.querySelector('[data-rmode={mode}]').click();")
                self.assertEqual(hover_cover(selector), library_zoom)

    def test_roam_selected_uses_display_order_and_resumes_the_subset(self):
        self.view.resize(390,780)
        self.wait_js("innerWidth===390")
        for route in ('library','browse'):
            if route=='browse':
                self.js("location.hash='#browse'")
                self.wait_js("document.querySelector('.media-grid.roam .card-check')")
            ids=self.js("""const checks=[...document.querySelectorAll('.card-check')];
                checks[2].click(); checks[0].click();
                return [checks[0],checks[2]].map(c=>Number(c.dataset.select))""")
            self.assertTrue(self.js("""const r=document.querySelector('#selection-bar').getBoundingClientRect();
                return r.left>=0 && r.right<=innerWidth && r.bottom<=innerHeight"""))
            self.pointer_click('[data-action=roam-selected]')
            self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]') && history.state?.roamReader")
            self.assertEqual(self.js("return history.state.roamReader.ids"),ids)
            self.assertTrue(self.js("return document.querySelector('[data-reader=previous]').disabled"))
            self.pointer_click('[data-reader=next]')
            self.wait_js("document.querySelector('.roam-reader-count').textContent==='2 / 2' && history.state.roamReader.index===1")
            self.assertTrue(self.js("return document.querySelector('[data-reader=next]').disabled"))
            self.pointer_click('[data-reader=close]')
            self.wait_js("!history.state?.roamReader && !document.querySelector('#roam-reader').open")
            self.assertEqual(self.js("return document.querySelectorAll('.card-check:checked').length"),2)
            self.js("location.hash='#roam'")
            self.wait_js("document.querySelector('[data-rresume]')")
            self.js("document.querySelector('[data-rresume]').click()")
            self.wait_js(f"document.body.dataset.page==='{route}' && document.querySelector('#roam-reader[open][aria-busy=false]')")
            self.assertEqual(self.js("return history.state.roamReader.ids"),ids)
            self.assertEqual(self.js("return history.state.roamReader.index"),1)
            self.pointer_click('[data-reader=close]')
            self.wait_js("!history.state?.roamReader && !document.querySelector('#roam-reader').open")

    def test_roam_resume_on_first_ready_frame_waits_for_destination(self):
        self.js(f"document.querySelector('[data-select=\"{self.single}\"]').click()")
        self.js("document.querySelector('[data-action=roam-selected]').click()")
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]')")
        self.js("document.querySelector('[data-reader=close]').click()")
        self.wait_js("!history.state?.roamReader && !document.querySelector('#roam-reader').open")
        # Click as the overview becomes ready, before the next hashchange event.
        self.js("""
            const ready=new MutationObserver(()=>{
                const resume=document.querySelector('[data-rresume]');
                if(!resume || !document.querySelector('#rv-content:not([aria-busy])')) return;
                ready.disconnect();
                resume.click();
            });
            ready.observe(document.querySelector('#roam-home'),
                {subtree:true,attributes:true,attributeFilter:['aria-busy']});
            location.hash='#roam';
        """)
        self.wait_js("document.body.dataset.page==='library' && document.querySelector('#roam-reader[open][aria-busy=false]')")
        self.assertEqual(self.js("return history.state.roamReader.ids"), [self.single])

    def test_roam_jump_and_favorites_keep_the_overview_accessible(self):
        self.addCleanup(self.db.restore_annotations, self.db.annotation_snapshot([self.single]))
        self.db.save_editor([dict(id=self.single, favorite=True)])
        self.js("location.hash='#roam'")
        self.wait_js("document.querySelector('.rv-home-gallery .rv-work')")
        for width in (1280,390):
            self.view.resize(width,720)
            self.wait_js(f"innerWidth==={width}")
            self.pointer_click('[data-rjump]')
            self.wait_js("scrollY>0 && document.activeElement.id==='rv-gallery-title'")
            self.assertTrue(self.js("""const box=s=>document.querySelector(s).getBoundingClientRect();
                return box('#rv-gallery-title').top>=box('.rv-navigation').bottom-1 &&
                    box('.rv-navigation').top>=box('.topbar').bottom-1 &&
                    document.documentElement.scrollWidth<=innerWidth"""))
            QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_F,Qt.KeyboardModifier.ControlModifier)
            self.wait_js("document.activeElement.matches('.rv-home-gallery [name=q]')")
            self.pointer_click('[data-rfield=fav]')
            self.wait_js("document.querySelector('.rv-chips [data-rclear=fav]') && document.querySelector('.rv-gallery .rv-work')")
            self.assertTrue(self.js("""return [...document.querySelectorAll('.rv-gallery .rv-star')]
                .every(star=>star.getAttribute('aria-pressed')==='true')"""))
            self.pointer_click('[data-rmode=home]')
            self.wait_js("scrollY===0")
            self.pointer_click('[data-rjump]')
            self.wait_js("scrollY>0 && document.querySelector('[data-rfield=fav]').checked")
            self.pointer_click('.rv-chips [data-rclear=fav]')
            self.wait_js("document.querySelectorAll('.rv-gallery .rv-work').length===5")
            self.pointer_click('[data-rmode=home]')
            self.wait_js("scrollY===0")

    def test_roam_discovery_from_work_history_reader_and_phone(self):
        tag = self.db.save_web_tag("风帆与海岸")
        self.addCleanup(self.db.delete_tag,tag)
        for n in range(3):
            path=paths.MEDIA_DIR / ("帆影日记 " + str(n+1) + ".png")
            harbour_scene(n).save(path)
            mid=self.db.insert_media(path.name,paths.to_rel(path),path.name,"image",path.stat().st_size,720,440,
                                     imported_at=f"202{n}-04-16")
            self.addCleanup(self.db.delete_media,mid)
            self.db.add_tags_to_medias([mid],[tag])
            generate_thumbnail(path,"image",mid)
        self.js("location.hash='#library?spec='+encodeURIComponent(JSON.stringify({keyword:'帆影日记'}))")
        self.wait_js("document.querySelectorAll('.media-card').length===3")
        self.pointer_click('.card-preview')
        self.wait_js("""(()=>{const b=document.querySelector('#detail[open] [data-action=discover-related]');
            if(!b)return false;
            const r=b.getBoundingClientRect();
            return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
        })()""")
        self.pointer_click('[data-action=discover-related]')
        self.wait_js("document.querySelectorAll('.rv-discover .rv-work').length===2 && !document.querySelector('#detail[open]')")
        self.wait_js("[...document.querySelectorAll('.rv-discover img')].every(img=>img.naturalWidth)")
        self.assertIn("帆影日记",self.js("return document.querySelector('[data-intro]').textContent"))
        self.layout_guide_shot('discovery-1', '#roam-home')
        self.pointer_click('[data-discover=forgotten]')
        self.wait_js("document.querySelector('.discover-options').open")
        self.assertIn("已关闭",self.js("return document.querySelector('[data-history-state]').textContent"))
        self.pointer_click('[data-history-on]')
        self.wait_js("document.querySelector('[data-history-on]').checked")
        self.pointer_click('[data-discover=similar]')
        self.wait_js("document.querySelectorAll('.rv-discover .rv-work').length===2")
        self.pointer_click('.rv-discover .rv-work')
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]') && document.querySelector('.roam-reader-count').textContent==='1 / 2'")
        self.js("document.querySelector('[data-reader=close]').click()")
        self.wait_js("!document.querySelector('#roam-reader[open]')")
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'discover',pick:'time',q:'帆影日记'}))")
        self.wait_js("document.querySelectorAll('.rv-discover .rv-work').length===3")
        self.pointer_click('.discover-options summary')
        self.wait_js("document.querySelector('[data-history-state]').textContent.includes('1 件')")
        self.layout_guide_shot('discovery-2', '#roam-home')
        self.pointer_click('[data-history-clear]')
        self.wait_js("document.querySelector('[data-history-clear]').disabled")
        self.pointer_click('[data-history-on]')
        self.wait_js("document.querySelector('[data-history-state]').textContent.includes('已关闭')")
        self.profile.setHttpUserAgent(self.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
        self.view.resize(375,740)
        self.page.setUrl(QUrl(self.url+'?phone=discover#roam'))
        self.wait_js("document.querySelector('#phone-nav') && document.querySelector('[data-rmode=discover]')")
        self.pointer_click('[data-rmode=discover]')
        self.wait_js("document.querySelector('.rv-discover .rv-work')")
        self.js("const s=document.querySelector('.discover-mix input');s.value='85';s.dispatchEvent(new Event('change'))")
        self.wait_js("document.querySelector('.rv-discover .rv-work') && !document.querySelector('[data-next-set]').disabled")
        self.pointer_click('[data-discover=random]')
        self.wait_js("document.querySelector('[data-discover=random][aria-pressed=true]') && document.querySelector('.rv-discover .rv-work')")
        self.pointer_click('[data-next-set]')
        self.wait_js("document.querySelector('.rv-discover .rv-work') && !document.querySelector('[data-next-set]').disabled")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))

    def test_roam_overview_sparse_shelves_and_empty_library(self):
        recent = self.service.roam_overview(1, [], False)["recent"]
        overview = dict(recent=[], related=[], older=recent[:1])
        with patch.object(self.service, 'roam_overview', return_value=overview):
            self.js("location.hash='#roam'")
            self.wait_js("document.querySelectorAll('.rv-spread .rv-card').length===1")
            self.js("document.querySelector('.rv-feature [data-rshelf]').click()")
            self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]') && document.querySelector('.roam-reader-count').textContent==='1 / 1'")
            self.js("document.querySelector('[data-reader=close]').click()")
            self.wait_js("!document.querySelector('#roam-reader').open")
            overview['older'] = recent[1:4]
            self.js("document.querySelector('[data-rshuffle]').click()")
            self.wait_js("document.querySelectorAll('.rv-spread .rv-card').length===3")
            self.assertEqual(int(self.js("return document.querySelector('.rv-feature [data-rstar]').dataset.rstar")), recent[1]['id'])
            overview['older']=recent[:5]
            self.js("document.querySelector('[data-rshuffle]').click()")
            self.wait_js("document.querySelectorAll('.rv-shelf-row .rv-card').length===5")
            self.assertTrue(self.js("""const row=document.querySelector('.rv-shelf-row'),cards=[...row.children].map(c=>c.getBoundingClientRect());
                return cards.every(r=>Math.abs(r.y-cards[0].y)<1) && Math.abs(cards.at(-1).right-row.getBoundingClientRect().right)<2"""))
            self.layout_guide_shot('roamOverview-1')
            overview['older'] = []
            self.js("document.querySelector('[data-rshuffle]').click()")
            self.wait_js("document.querySelector('.rv-feature [data-rshelf=all]')")
            with patch.object(self.db, 'roam_page', return_value=dict(items=[], total=0)):
                self.js("document.querySelector('#refresh').click()")
                self.wait_js("document.querySelector('#rv-content > .rv-empty [data-action=import]')")
                self.assertFalse(self.js("return !!document.querySelector('[data-rstart],.rv-feature')"))

    def test_roam_modes_search_history_favorites_and_mobile(self):
        before = self.db.annotation_snapshot([self.gid, self.single, *[r["id"] for r in self.db.list_media(limit=5)]])
        self.addCleanup(self.db.restore_annotations, before)
        tag = self.db.get_or_create_tag("海岸主题")
        self.addCleanup(self.db.delete_tag, tag)
        self.db.add_tags_to_medias([self.gid, self.single], [tag])
        self.db.save_collection("我的海岸", {"tag_ids": [tag]})
        cid = next(r["id"] for r in self.db.list_collections() if r["name"] == "我的海岸")
        self.addCleanup(self.db.delete_collection, cid)
        self.js("location.href='?roam-ui#roam'")

        def wait(selector):
            self.wait_js(f"document.querySelector({json.dumps(selector)})")
        def click(selector):
            wait(selector)
            self.js(f"document.querySelector({json.dumps(selector)}).scrollIntoView({{block:'center',inline:'center'}})")
            self.pointer_click(selector)
        def search(text):
            self.js(f"const f=document.querySelector('[data-rsearch]');f.elements.q.value={json.dumps(text)};f.requestSubmit()")
        def field(name, value):
            self.js(f"const e=document.querySelector('[data-rfield={name}]');e.value={json.dumps(value)};e.dispatchEvent(new Event('change',{{bubbles:true}}))")
        def mode(name):
            click(f"[data-rmode={name}]")
            self.wait_js(f"document.querySelector('.rv-nav [aria-current]')?.dataset.rmode==='{name}' && !document.querySelector('#rv-content[aria-busy]')")
        def read_first():
            click('[data-rindex="0"]')
            wait('#roam-reader[open][aria-busy=false] [data-reader=favorite]')
        def close_reader():
            QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Escape)
            self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")

        wait('.rv-home-gallery .rv-work')
        self.assertEqual(self.js("return document.querySelectorAll('.rv-nav button svg').length"),6)
        self.assertTrue(self.js("return !!document.querySelector('[data-rmode=discover]')"))
        self.assertEqual(self.js("return document.querySelector('.rv-nav [aria-current]').dataset.rmode"),'home')
        read_first()
        click('[data-reader=next]')
        self.wait_js("document.querySelector('.roam-reader-count').textContent==='2 / 5'")
        close_reader()
        self.assertEqual(self.js("return document.activeElement.dataset.rindex"), "0")
        mode('time')
        wait('.rv-day h3')
        self.assertEqual(self.js("return document.querySelector('[data-rfield=month]').value"),'')
        month=self.js("return document.querySelector('[data-rfield=month]').options[1].value")
        field('month',month)
        self.wait_js("location.hash.includes('month') && !!document.querySelector('.rv-day')")
        read_first()
        close_reader()
        self.assertEqual(self.js("return document.querySelector('[data-rfield=month]').value"),month)
        mode('themes')
        click(f'[data-rtopic="collection:{cid}"]')
        self.wait_js("document.querySelectorAll('.rv-card').length===2")
        search('Search fixture')
        self.wait_js("document.querySelectorAll('.rv-card').length===1")
        read_first()
        close_reader()
        click('[data-rdirectory]')
        wait('.rv-topics')
        mode('walk')
        wait('.rv-walk')
        work=self.js("return document.querySelector('.rv-walk h2').textContent")
        click('[data-rstep="1"]')
        self.wait_js(f"document.querySelector('.rv-walk h2') && document.querySelector('.rv-walk h2').textContent!=={json.dumps(work)}")
        click('[data-rstep="-1"]')
        self.wait_js(f"document.querySelector('.rv-walk h2')?.textContent==={json.dumps(work)}")
        star=self.js("const b=document.querySelector('.rv-walk [data-rstar]');return [b.dataset.rstar,b.getAttribute('aria-pressed')]")
        click('.rv-walk [data-rstar]')
        self.wait_js(f"document.querySelector('.rv-walk [data-rstar]').getAttribute('aria-pressed')!=={json.dumps(star[1])}")
        mode('compact')
        wait('.rv-compact')
        self.assertNotEqual(self.js(f"return document.querySelector('[data-rstar=\"{star[0]}\"]').getAttribute('aria-pressed')"),star[1])
        search('海岸')
        self.wait_js("document.querySelectorAll('.rv-card').length===2")
        field('type','group')
        self.wait_js("document.querySelectorAll('.rv-card').length===1")
        field('order','name')
        self.wait_js("document.querySelector('[data-rfield=order]').value==='name' && document.querySelector('.rv-card')")
        click('[data-rreset]')
        self.wait_js("document.querySelectorAll('.rv-card').length===5")
        search('确实不存在')
        wait('.rv-empty [data-rreset]')
        click('.rv-empty [data-rreset]')
        self.wait_js("document.querySelectorAll('.rv-card').length===5")
        mode('home')
        wait('.rv-home-tools')
        self.view.resize(390,740)
        self.wait_js("innerWidth===390")
        self.wait_js("document.documentElement.scrollWidth<=innerWidth")
        self.layout_guide_shot('roamOverview-8')
        mode('compact')
        click('.rv-filter summary')
        wait('.rv-filter[open]')
        field('type','image')
        wait('.rv-chips [data-rclear=type]')
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
        read_first()
        click('[data-reader=close]')
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")
        mode('home')
        click('[data-rresume]')
        wait('#roam-reader[open] [data-reader=favorite]')
        self.assertTrue(self.js("return location.hash.includes('compact')"))
        close_reader()

    def test_timeline_scrolls_to_oldest_and_filters_by_month(self):
        from PIL import ImageDraw
        for i in range(123):
            name=f'山色习作-{i+1:03}.png'
            path=paths.MEDIA_DIR/name
            picture=Image.new('RGB',(180,120),(207+i%36,221-i%28,208))
            draw=ImageDraw.Draw(picture)
            draw.ellipse((110-i%30,12,138-i%30,40),fill='#fff0c5')
            draw.polygon([(0,90),(56+i%50,38),(150,88),(180,55),(180,120),(0,120)],fill='#779a90')
            draw.polygon([(0,83),(44,66),(120-i%40,95),(180,64),(180,120),(0,120)],fill='#456b67')
            picture.save(path)
            mid=self.db.insert_media(name,paths.to_rel(path),name,'image',path.stat().st_size,180,120)
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,'image',mid)
            date='2025-06-01' if i<3 else '2025-05-10' if i<122 else '2010-01-01'
            with self.db.conn:
                self.db.conn.execute("UPDATE media SET imported_at=? WHERE id=?", (date,mid))
        self.js("""location.hash='roam?'+new URLSearchParams({spec:JSON.stringify({mode:'time',q:'山色习作'})})""")
        self.wait_js("document.querySelectorAll('.rv-dates .rv-work').length===60")
        self.assertTrue(self.js("return document.querySelector('.rv-footer').hidden"))
        self.capture_editor_guide('timeline','MFM_TIMELINE_GUIDE_DIR')
        for index in (60,122):
            self.js("window.scrollTo(0,document.body.scrollHeight)")
            self.wait_js(f"document.querySelector('.rv-dates [data-rindex=\"{index}\"]')")
        self.js("window.scrollTo(0,document.body.scrollHeight)")
        self.wait_js("document.querySelector('.rv-footer').getBoundingClientRect().bottom<=innerHeight+1")
        self.assertTrue(self.js("return !!document.querySelector('.rv-footer:not([hidden])')"))
        self.assertFalse(self.js("return !!document.querySelector('.rv-dates [data-rindex=\"0\"]')"))
        self.js("document.querySelector('[data-rindex=\"122\"]').click()")
        self.wait_js("document.querySelector('#roam-reader[aria-busy=false]') && document.querySelector('.roam-reader-count')?.textContent==='123 / 123'")
        self.assertEqual(self.js("return document.querySelector('.roam-reader-name').textContent"),'山色习作-123.png')
        self.js("document.querySelector('[data-reader=close]').click()")
        self.wait_js("!document.querySelector('#roam-reader').open")
        self.js("""const m=document.querySelector('[data-rfield=month]');m.value='2010-01';m.dispatchEvent(new Event('change',{bubbles:true}))""")
        self.wait_js("document.querySelectorAll('.rv-work').length===1 && document.querySelector('.rv-day h3')?.textContent==='2010-01-01'")
        self.js("""const m=document.querySelector('[data-rfield=month]');m.value='';m.dispatchEvent(new Event('change',{bubbles:true}))""")
        self.wait_js("document.querySelector('.rv-resultbar')?.textContent.includes('123 件作品')")

    def test_gallery_scrolls_across_batches_and_restores_position(self):
        for i in range(185):
            name=f'连续画廊-{i:03}.png'
            path=paths.MEDIA_DIR/name
            Image.new('RGB',(60,80),(30,i,140)).save(path)
            mid=self.db.insert_media(name,paths.to_rel(path),name,'image',path.stat().st_size,60,80)
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,'image',mid)
        self.js("""const original=fetch;window.calls=[];
            window.fetch=async(url,...args)=>{
                if(String(url).startsWith('/api/roam/items?')){
                    const offset=Number(new URL(url,location.origin).searchParams.get('offset'));
                    calls.push(offset);
                    if(offset===60 && calls.filter(n=>n===60).length===1)throw Error('test');
                }
                return original(url,...args);
            };
            location.hash='roam?'+new URLSearchParams({spec:JSON.stringify({mode:'gallery',q:'连续画廊',order:'name'})})""")
        self.wait_js("document.querySelectorAll('.rv-gallery .rv-work').length===60")
        self.assertTrue(self.js("return document.querySelector('.rv-footer').hidden"))
        self.assertFalse(self.js("return !!document.querySelector('#rv-content .pagination')"))
        self.js("scrollTo(0,document.body.scrollHeight)")
        self.wait_js("document.querySelector('.rv-gallery-notice button')")
        self.js("document.querySelector('.rv-gallery-notice button').click()")
        self.wait_js("document.querySelector('[data-rindex=\"60\"]')")
        self.js("document.querySelector('[data-rindex=\"60\"]').scrollIntoView({block:'center'});document.querySelector('[data-rindex=\"60\"]').click()")
        self.wait_js("document.querySelector('#roam-reader[aria-busy=false]') && document.querySelector('.roam-reader-count').textContent==='61 / 185'")
        self.js("document.querySelector('[data-reader=previous]').click()")
        self.wait_js("document.querySelector('.roam-reader-count').textContent==='60 / 185' && document.querySelector('.roam-reader-name').textContent==='连续画廊-059.png'")
        self.js("document.querySelector('[data-reader=close]').click()")
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")
        for index in (120,180):
            self.js("scrollTo(0,document.body.scrollHeight)")
            self.wait_js(f"document.querySelector('[data-rindex=\"{index}\"]')")
        self.js("const last=document.querySelector('[data-rindex=\"184\"]');last.focus();last.scrollIntoView({block:'center'})")
        self.assertFalse(self.js("return document.querySelector('.rv-footer').hidden"))
        self.wait_js("!document.querySelector('[data-rindex=\"0\"],[data-rindex=\"60\"]')")
        self.assertLessEqual(self.js("return document.querySelectorAll('.rv-gallery .rv-work').length"),120)
        self.js("window.lastTop=()=>document.querySelector('[data-rindex=\"184\"]').getBoundingClientRect().top;window.beforeTop=lastTop();document.querySelector('[data-rmode=time]').click()")
        self.wait_js("document.querySelector('.rv-day')")
        self.js("document.querySelector('[data-rmode=home]').click()")
        self.wait_js("document.querySelector('[data-rindex=\"184\"]') && Math.abs(lastTop()-beforeTop)<2")
        self.js("scrollTo(0,0)")
        self.wait_js("document.querySelector('[data-rindex=\"0\"]')")
        self.assertEqual(self.js("return calls.filter(n=>n===60).length"),2)
        self.js("location.hash += '&page=2'")
        self.wait_js("""document.querySelector('[data-rindex="120"]') &&
            Math.abs(document.querySelector('[data-rindex="120"]').getBoundingClientRect().top)<2""")
        self.js("""const read=fetch;window.fetch=async(url,...args)=>{
                if(String(url).includes('/api/roam/items?') && String(url).endsWith('offset=180')){
                    await new Promise(resolve=>window.releaseBatch=resolve);
                }
                return read(url,...args);
            };scrollTo(0,document.body.scrollHeight)""")
        self.wait_js("window.releaseBatch")
        self.js("""const form=document.querySelector('[data-rsearch]');
            form.elements.q.value='没有这一件';form.requestSubmit()""")
        self.wait_js("document.querySelector('#rv-content .rv-empty')")
        self.js("releaseBatch()")
        QTest.qWait(100)
        self.assertFalse(self.js("return !!document.querySelector('.rv-gallery')"))

    def test_gallery_video_has_clear_still_before_and_after_hover(self):
        import random
        import subprocess
        from PIL import ImageDraw
        ffmpeg=paths.find_tool('ffmpeg')
        if not ffmpeg:self.skipTest('Video fixture needs ffmpeg')
        for i,(title,sky) in enumerate([('海湾初灯','#355f7c'),('渡口晚照','#a57775'),('雾中灯塔','#778796'),('雨后街灯','#50637b')]):
            w,h=(960,640) if i%2 else (640,960)
            if i==0:w,h=960,1440
            img=Image.new('RGB',(w,h),sky)
            draw=ImageDraw.Draw(img)
            rng=random.Random(i)
            draw.ellipse((w*.58,h*.14,w*.76,h*.14+w*.18),fill='#efce93')
            for j,color in enumerate(('#496474','#374f60','#243847')):
                x=-15
                while x<w:
                    side=rng.randint(40,95)
                    roof=rng.randint(int(h*(.35+j*.12)),int(h*(.62+j*.10)))
                    draw.rectangle((x,roof,x+side,h),fill=color)
                    for y in range(roof+12,h,22):
                        for xx in range(x+6,x+side-5,13):
                            if rng.random()<.26:draw.rectangle((xx,y,xx+4,y+7),fill='#e7b87e')
                    x+=side+rng.randint(1,6)
            name='港湾画廊样片-'+title
            path=paths.MEDIA_DIR/(name+'.png')
            img.save(path)
            kind='image'
            if i==0:
                clip=path.with_suffix('.webm')
                subprocess.run([ffmpeg,'-y','-v','error','-loop','1','-framerate','4','-i',str(path),
                                '-t','2','-vf',"eq=brightness=0.2:enable='gte(t,0.5)'",
                                '-c:v','libvpx-vp9','-threads','1','-pix_fmt','yuv420p',str(clip)],check=True,timeout=25)
                path=clip;kind='video'
            mid=self.db.insert_media(path.name,paths.to_rel(path),title,kind,path.stat().st_size,w,h,
                                     imported_at=f'2020-03-{9-i:02}T12:00:00')
            self.addCleanup(self.db.delete_media,mid)
            generate_thumbnail(path,kind,mid)
            if i==0:video_id=mid
        self.js("location.hash='roam?'+new URLSearchParams({spec:JSON.stringify({mode:'gallery',q:'港湾画廊样片'})})")
        still=f".rv-gallery img[src='/preview/{video_id}']"
        self.wait_js(f'document.querySelector("{still}")?.naturalHeight===1280')
        def sky_pixel(selector):
            return self.js(f'const img=document.querySelector({json.dumps(selector)}),ctx=document.createElement("canvas").getContext("2d");'
                           'ctx.drawImage(img,0,0);return [...ctx.getImageData(2,2,1,1).data].slice(0,3)')
        first_sky = sky_pixel(still)
        for observed, expected in zip(first_sky, (0x35,0x5f,0x7c)):
            self.assertAlmostEqual(observed, expected, delta=8)
        self.assertTrue(self.js("""return [...document.querySelectorAll('.rv-gallery .rv-card')].every(card=>
            Math.abs(card.clientWidth-card.querySelector('.rv-picture').clientWidth)<2)"""))
        self.assertFalse(self.js("return performance.getEntriesByType('resource').some(r=>new URL(r.name).pathname.startsWith('/media/'))"))
        self.capture_editor_guide('gallery','MFM_GALLERY_GUIDE_DIR')
        self.js("""Object.defineProperty(window,'devicePixelRatio',{configurable:true,value:2});
            document.querySelector('[data-rdensity=wide]').click()""")
        still=f".rv-gallery img[src='/preview/{video_id}?size=2560']"
        self.wait_js(f'document.querySelector("{still}")?.naturalHeight===1440')
        x, y = self.js(f"""const frame=document.querySelector("{still}").parentElement;
            frame.scrollIntoView({{block:'center'}});
            const r=frame.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];""")
        QTest.mouseMove(self.view.focusProxy(), QPoint(round(x), round(y)))
        self.wait_js("document.querySelector('.rv-gallery video.ready')?.videoHeight===1440 && document.querySelector('.rv-gallery video').currentTime>0")
        self.assertTrue(self.js("""const video=document.querySelector('.rv-gallery video');
            return video.getBoundingClientRect().width > video.parentElement.getBoundingClientRect().width;"""))
        QTest.mouseMove(self.view.focusProxy(), QPoint(5, 5))
        self.wait_js(f'!document.querySelector(".rv-gallery video") && document.querySelector("{still}")?.naturalHeight===1440')
        for observed, expected in zip(sky_pixel(still), first_sky):
            self.assertAlmostEqual(observed, expected, delta=4)

    def test_roam_reader_rotation_fits_image_and_lightbox_and_resets(self):
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery'}))")
        self.wait_js(f"document.querySelector('.rv-gallery [data-rstar=\"{self.single}\"]')")
        card=f'.rv-gallery [data-rstar="{self.single}"]'
        self.js(f'document.querySelector({json.dumps(card)}).previousElementSibling.click()')
        self.wait_js("document.querySelector('#roam-reader img')?.naturalWidth")
        self.assertTrue(self.js("""return [...document.querySelectorAll('.roam-reader-rotation button')].length===2 &&
            [...document.querySelectorAll('.roam-reader-rotation button')].every(button=>
                !button.textContent.trim() && button.querySelector('svg') &&
                button.title===button.getAttribute('aria-label'))"""))
        self.js("window.picture=document.querySelector('#roam-reader img')")
        self.pointer_click('[data-reader=rotate-left]')
        self.wait_js("picture.dataset.viewRotation==='270'")
        fits="""(()=>{const r=picture.getBoundingClientRect(), s=picture.closest('.roam-reader-stage').getBoundingClientRect();
            return ['top','left','width','height'].every(k=>Math.abs(r[k]-s[k])<1)})()"""
        self.wait_js(fits)
        self.view.resize(360,640)
        self.wait_js("innerWidth===360 && "+fits)
        self.assertTrue(self.js("return document.querySelector('#roam-reader').scrollWidth===document.querySelector('#roam-reader').clientWidth"))
        self.pointer_click('#roam-reader .detail-image-open')
        self.wait_js("document.querySelector('#lightbox[open] img')?.naturalHeight===120")
        self.assertEqual(self.js("const r=document.querySelector('#lightbox img').getBoundingClientRect();return [r.width,r.height]"),[120,80])
        self.pointer_click('[data-image-zoom=in]')
        self.wait_js("document.querySelector('#lightbox img').getBoundingClientRect().width===150")
        self.pointer_click('#lightbox-close')
        for angle in ('0','90','180','270','0','90'):
            self.pointer_click('[data-reader=rotate-right]')
            self.wait_js(f"picture.dataset.viewRotation==='{angle}'")
        self.js("const n=document.querySelector('[data-reader=next]');(n.disabled?document.querySelector('[data-reader=previous]'):n).click()")
        self.wait_js("!picture.isConnected && document.querySelector('#roam-reader[aria-busy=false] img')")
        self.assertFalse(self.js("return !!document.querySelector('#roam-reader img').dataset.viewRotation"))
        self.pointer_click('[data-reader=close]')
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")
        self.js(f'document.querySelector({json.dumps(card)}).previousElementSibling.click()')
        self.wait_js("document.querySelector('#roam-reader img')?.naturalWidth")
        self.assertFalse(self.js("return !!document.querySelector('#roam-reader img').dataset.viewRotation"))

    def test_roam_reader_rotation_available_for_animation_and_hidden_for_audio(self):
        import wave
        gif=paths.MEDIA_DIR/'rotation-fixture-motion.gif'
        frames=[Image.new('RGB',(56,32),color) for color in ('teal','orange')]
        frames[0].save(gif,save_all=True,append_images=frames[1:],duration=100,loop=0)
        sound=gif.with_name('rotation-fixture-audio.wav')
        with wave.open(str(sound),'wb') as out:
            out.setparams((1,2,8000,0,'NONE',''))
            out.writeframes(bytes(16000))
        for file,kind in [(gif,'animation'),(sound,'audio')]:
            mid=self.db.insert_media(file.name,paths.to_rel(file),file.name,kind,file.stat().st_size)
            self.addCleanup(self.db.delete_media,mid)
            if kind=='animation':motion_id=mid
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery',q:'rotation-fixture'}))")
        button=f'.rv-gallery [data-rstar="{motion_id}"]'
        self.wait_js(f'document.querySelector({json.dumps(button)})')
        self.js(f'document.querySelector({json.dumps(button)}).previousElementSibling.click()')
        self.wait_js("document.querySelector('#roam-reader img')?.naturalWidth===56")
        self.pointer_click('[data-reader=rotate-left]')
        self.wait_js("document.querySelector('#roam-reader img').dataset.viewRotation==='270'")
        self.js("const n=document.querySelector('[data-reader=next]');(n.disabled?document.querySelector('[data-reader=previous]'):n).click()")
        self.wait_js("document.querySelector('#roam-reader audio') && document.querySelector('.roam-reader-rotation').hidden")

    def test_roam_reader_rotation_keeps_video_playing(self):
        import subprocess
        from PIL import ImageDraw
        ffmpeg=paths.find_tool('ffmpeg')
        if not ffmpeg:self.skipTest('Video fixture needs ffmpeg')
        # A sideways lighthouse gives the before/after guide images a visible orientation.
        frame=Image.new('RGB',(420,540),'#a4cfdf')
        draw=ImageDraw.Draw(frame)
        draw.ellipse((74,71,139,136),fill='#fff0bd')
        draw.rectangle((0,361,420,540),fill='#56879c')
        draw.polygon([(0,410),(126,376),(208,387),(247,365),(357,397),(420,395),(420,540),(0,540)],fill='#405f61')
        draw.polygon([(177,380),(189,191),(231,191),(245,380)],fill='#f0e2c8')
        draw.polygon([(184,268),(186,233),(234,233),(237,268)],fill='#ad5040')
        draw.rectangle((184,171,236,194),fill='#344749')
        draw.rectangle((190,175,230,188),fill='#f8c976')
        draw.polygon([(178,172),(210,144),(241,172)],fill='#914636')
        png=paths.DATA_DIR/'reader-rotated-source.png'
        frame.transpose(Image.Transpose.ROTATE_90).save(png)
        clip=paths.MEDIA_DIR/'海角灯塔-旋转示例.webm'
        subprocess.run([ffmpeg,'-y','-v','error','-loop','1','-framerate','4','-i',str(png),
                        '-t','8','-c:v','libvpx-vp9','-threads','1','-pix_fmt','yuv420p',str(clip)],check=True,timeout=25)
        mid=self.db.insert_media(clip.name,paths.to_rel(clip),clip.name,'video',clip.stat().st_size,540,420)
        self.addCleanup(self.db.delete_media,mid)
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery',q:'海角灯塔-旋转示例'}))")
        card=f'.rv-gallery [data-rstar="{mid}"]'
        self.wait_js(f'document.querySelector({json.dumps(card)})')
        self.js(f'document.querySelector({json.dumps(card)}).previousElementSibling.click()')
        self.wait_js("document.querySelector('#roam-reader video')?.videoWidth===540")
        self.pointer_click('[data-reader=rotate-right]')
        self.wait_js("document.querySelector('#roam-reader video').dataset.viewRotation==='90'")
        self.assertTrue(self.js("""const v=document.querySelector('#roam-reader video'), s=v.closest('.roam-reader-stage');
            const m=new DOMMatrix(getComputedStyle(v).transform);
            return m.b===1 && m.c===-1 && Math.abs(v.clientWidth-s.clientHeight)<=1 && Math.abs(v.clientHeight-s.clientWidth)<=1"""))
        self.js("window.clip=document.querySelector('#roam-reader video');clip.muted=true;clip.currentTime=2;clip.play()")
        self.wait_js("clip.currentTime>2.1 && !clip.paused")
        self.pointer_click('[data-reader=rotate-left]')
        self.wait_js("clip.dataset.viewRotation==='0' && document.querySelector('#roam-reader video')===clip && !clip.paused && clip.currentTime>2.5")
        self.js("clip.pause();window.atPause=clip.currentTime")
        self.wait_js("clip.paused && clip.readyState>=3")
        self.pointer_click('[data-reader=rotate-left]')
        self.wait_js("clip.dataset.viewRotation==='270'")
        self.assertTrue(self.js("return clip.paused && clip.controls"))
        self.assertAlmostEqual(self.js("return clip.currentTime"),self.js("return atPause"),delta=.12)
        self.pointer_click('[data-reader=close]')
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")
        self.capture_editor_guide('reader-rotation','MFM_ROTATION_GUIDE_DIR')

    def test_roam_gallery_favorite_visibility_after_closing_reader(self):
        self.addCleanup(self.db.restore_annotations, self.db.annotation_snapshot([self.single]))
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery'}))")
        star = f'.rv-gallery [data-rstar="{self.single}"]'
        selector = json.dumps(star)
        self.wait_js(f"document.querySelector({selector})")
        self.js(f"""window.favoriteCard=document.querySelector({selector}).closest('.rv-card');
            window.openWork=favoriteCard.querySelector('.rv-work');
            openWork.scrollIntoView({{block:'center'}});""")
        target = self.view.focusProxy()
        away = QPoint(8, 8)
        QTest.mouseMove(target, away)
        self.wait_js("!favoriteCard.matches(':hover') && getComputedStyle(favoriteCard.querySelector('.rv-star')).opacity==='0'")
        x, y = self.js("const r=openWork.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]")
        QTest.mouseMove(target, QPoint(round(x), round(y)))
        self.wait_js("getComputedStyle(favoriteCard.querySelector('.rv-star')).opacity==='1'")
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=QPoint(round(x), round(y)))
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]')")
        self.pointer_click('[data-reader=close]')
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")
        QTest.mouseMove(target, away)
        self.wait_js("!favoriteCard.matches(':hover')")
        self.assertTrue(self.js("return document.activeElement===openWork"))
        self.assertEqual(self.js("return getComputedStyle(favoriteCard.querySelector('.rv-star')).opacity"), '0')

        QTest.mouseClick(target, Qt.MouseButton.LeftButton, pos=QPoint(round(x), round(y)))
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]')")
        QTest.keyClick(target, Qt.Key.Key_Escape)
        self.wait_js("document.activeElement===openWork && !history.state?.roamReader")
        QTest.mouseMove(target, QPoint(12, 8))
        self.wait_js("!favoriteCard.matches(':hover')")
        self.assertEqual(self.js("return getComputedStyle(favoriteCard.querySelector('.rv-star')).opacity"), '0')

        QTest.keyClick(target, Qt.Key.Key_Tab)
        self.wait_js(f"document.activeElement.matches({selector}) && getComputedStyle(document.activeElement).opacity==='1'")
        QTest.keyClick(target, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
        self.wait_js("document.activeElement===openWork && openWork.matches(':focus-visible')")
        QTest.keyClick(target, Qt.Key.Key_Return)
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]')")
        QTest.keyClick(target, Qt.Key.Key_Escape)
        self.wait_js("document.activeElement===openWork && !history.state?.roamReader")
        QTest.mouseMove(target, QPoint(16, 8))
        self.wait_js("!favoriteCard.matches(':hover')")
        self.assertEqual(self.js("return getComputedStyle(favoriteCard.querySelector('.rv-star')).opacity"), '0')

        self.view.resize(600, 800)
        self.wait_js("innerWidth===600 && !favoriteCard.matches(':hover')")
        self.assertEqual(self.js("return getComputedStyle(favoriteCard.querySelector('.rv-star')).opacity"), '0')
        self.js("openWork.scrollIntoView({block:'center'})")
        self.pointer_click(star)
        self.wait_js(f"document.querySelector({selector})?.getAttribute('aria-pressed')==='true'")
        QTest.mouseMove(target, away)
        self.js("document.activeElement.blur()")
        self.wait_js(f"!document.querySelector({selector}).closest('.rv-card').matches(':hover')")
        self.assertEqual(self.js(f"return getComputedStyle(document.querySelector({selector})).opacity"), '1')

    def test_roam_gallery_layout_group_source_and_stable_reader_controls(self):
        wide = paths.MEDIA_DIR/"wide-roam.png"
        Image.new("RGB",(1400,350),"teal").save(wide)
        mid=self.db.insert_media(wide.name,paths.to_rel(wide),wide.name,"image",
                                 wide.stat().st_size,1400,350,imported_at="2099-05-06")
        self.addCleanup(self.db.delete_media,mid)
        generate_thumbnail(wide,"image",mid)
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery'}))")
        self.wait_js("document.querySelectorAll('.rv-packed .rv-card').length===6")
        geometry=self.js("""const grid=document.querySelector('.rv-gallery');
            const columns=getComputedStyle(grid).gridTemplateColumns.split(' ').length;
            const boxes=[...grid.querySelectorAll(".rv-card")].map(n=>n.getBoundingClientRect());
            return [columns,boxes[0].left,boxes[columns].left,boxes[columns].top,boxes[1].bottom]""")
        self.assertGreaterEqual(geometry[0],2)
        self.assertAlmostEqual(geometry[1],geometry[2],delta=1)
        self.assertLess(geometry[3],geometry[4])
        self.assertTrue(self.js("""const bounds=s=>document.querySelector(s).getBoundingClientRect();
            const f=bounds('.rv-filter summary'),q=bounds('.rv-search-line .rv-search'),o=bounds('.rv-search-line .select-trigger');
            return Math.abs(f.y-q.y)<1&&Math.abs(f.bottom-q.bottom)<1&&Math.abs(o.y-q.y)<1"""))
        self.js(f"document.querySelector('.rv-gallery [data-rstar=\"{self.gid}\"]').previousElementSibling.click()")
        self.wait_js(f"document.querySelector('#roam-reader img')?.getAttribute('src')==='/media/{self.members[0]}' && document.querySelector('#roam-reader img').naturalWidth>0")
        def controls():
            return self.js("""return ['previous','favorite','next'].flatMap(action=>{
                const r=document.querySelector('[data-reader='+action+']').getBoundingClientRect();
                return [r.x,r.y,r.width,r.height]})""")
        before=controls()
        self.pointer_click('[data-reader=info]')
        self.wait_js("!document.querySelector('#roam-reader-metadata').hidden")
        self.assertEqual(controls(),before)
        self.js("""const real=window.fetch.bind(window);
            window.fetch=async(url,...args)=>{
              if(String(url).startsWith('/api/detail?')){
                window.fetch=real;await new Promise(ok=>window.releaseDetail=ok);
              }return real(url,...args)
            };
            const next=document.querySelector('[data-reader=next]');
            (next.disabled?document.querySelector('[data-reader=previous]'):next).click()""")
        self.wait_js("!!window.releaseDetail")
        self.assertEqual(controls(),before)
        self.js("window.releaseDetail()")
        self.wait_js("document.querySelector('#roam-reader[aria-busy=false]')")
        self.assertEqual(controls(),before)
        self.pointer_click('[data-reader=close]')
        self.wait_js("!document.querySelector('#roam-reader').open")
        self.view.resize(900,800)
        self.js("document.querySelector('[data-rmode=themes]').click()")
        self.wait_js("document.querySelector('.rv-topic:last-child')?.style.flexBasis")
        self.assertTrue(self.js("""const grid=document.querySelector('.rv-topics');
            return Math.abs(grid.lastElementChild.getBoundingClientRect().right-grid.getBoundingClientRect().right)<1"""))
        self.js("location.hash='#roam'")
        self.wait_js("document.querySelector('[data-rstart]')")
        self.js(f"document.querySelector('.rv-shelf [data-rstar=\"{mid}\"]').click()")
        self.wait_js(f"document.querySelector('.rv-shelf [data-rstar=\"{mid}\"][aria-pressed=true].on') && !document.querySelector('#rv-content[aria-busy]')")
        self.assertFalse(self.js("return document.querySelector('#roam-reader').open"))
        self.pointer_click('[data-rstart]')
        self.wait_js("document.querySelector('.rv-walk .rv-queue button')")
        self.assertTrue(self.js("return !!document.querySelector('.rv-walk-aside p').textContent.trim()"))
        self.js("document.querySelector('.rv-queue button').click()")
        self.wait_js("document.querySelector('#roam-reader[open][aria-busy=false]') && document.querySelector('.roam-reader-count').textContent.startsWith('2 /')")

    def test_roam_handled_load_failures_reach_log_and_can_retry(self):
        self.service.diagnostics.clear()
        self.js("""const realFetch=window.fetch.bind(window);
            window.failNextRoute='/api/roam/items';
            window.fetch=(url,...options)=>{
                if(window.failNextRoute && String(url).startsWith(window.failNextRoute)){
                    window.failNextRoute=null;
                    return Promise.reject(new TypeError('private-test-marker'));
                }
                return realFetch(url,...options);
            };
            location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery'}));""")
        self.wait_js("!!document.querySelector('[data-rretry]')")
        self.js("document.querySelector('[data-rretry]').click()")
        self.wait_js("document.querySelector('.rv-picture img')?.naturalWidth>0")
        self.js(f"""document.querySelector('.rv-picture img').dispatchEvent(new Event('error'));
            window.failNextRoute='/api/detail?';
            document.querySelector('[data-rstar="{self.single}"]').previousElementSibling.click()""")
        self.wait_js("!!document.querySelector('#roam-reader[open] [data-reader=retry]')")
        self.js("document.querySelector('[data-reader=retry]').click()")
        self.wait_js("document.querySelector('#roam-reader img')?.naturalWidth>0")
        log=self.service.diagnostics.snapshot()['text']
        events={e['event'] for e in map(json.loads,log.splitlines())}
        self.assertTrue({'roam.list_failed','roam.poster_failed','roam.detail_failed'} <= events,events)
        self.assertNotIn('private-test-marker',log)

    def test_roam_reader_load_failure_retry_and_browser_back(self):
        self.service.diagnostics.clear()
        self.db.set_missing([self.single])
        self.addCleanup(self.db.set_missing,[self.single],False)
        self.js("location.hash='#roam?spec='+encodeURIComponent(JSON.stringify({mode:'gallery'}))")
        self.wait_js("document.querySelectorAll('.rv-gallery .rv-card').length===5")
        self.js(f"const button=document.querySelector('.rv-gallery [data-rstar=\"{self.single}\"]').previousElementSibling;button.scrollIntoView();window.galleryScroll=scrollY;button.click()")
        self.wait_js("document.querySelector('#roam-reader[open] [data-reader=retry]')")
        self.assertIn('原位置',self.js("return document.querySelector('.roam-reader-stage').textContent"))
        self.assertTrue(self.js("return document.querySelector('.roam-reader-rotation').hidden"))
        self.db.set_missing([self.single],False)
        self.pointer_click('[data-reader=retry]')
        self.wait_js("document.querySelector('#roam-reader img')?.naturalWidth>0")
        for _ in range(2):
            self.js("document.querySelector('#roam-reader img').dispatchEvent(new Event('error'))")
            self.wait_js("!!document.querySelector('#roam-reader [data-reader=retry]')")
            self.pointer_click('[data-reader=retry]')
            self.wait_js("document.querySelector('#roam-reader img')?.naturalWidth>0")
        events=[json.loads(line)['event'] for line in self.service.diagnostics.snapshot()['text'].splitlines()]
        self.assertIn('roam.file_missing',events)
        self.assertEqual(events.count('roam.preview_failed'),1)
        self.pointer_click('[data-reader=detail]')
        self.wait_js("document.querySelector('#detail[open] [data-action=detail-close]')")
        self.pointer_click('#detail [data-action=detail-close]')
        self.wait_js("!document.querySelector('#detail').open && !!history.state?.roamReader")
        self.js("history.back()")
        self.wait_js("!document.querySelector('#roam-reader').open")
        self.assertEqual(self.js("return scrollY"), self.js("return galleryScroll"))
        self.js("history.forward()")
        self.wait_js("document.querySelector('#roam-reader[open] img')?.naturalWidth>0")
        self.js("const n=document.querySelector('[data-reader=next]');(n.disabled?document.querySelector('[data-reader=previous]'):n).click()")
        self.wait_js("document.querySelector('.roam-reader-name').textContent && !document.querySelector('.roam-reader-name').textContent.includes('Search fixture')")
        self.pointer_click('[data-reader=close]')
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")

    def test_roam_reader_advances_and_returns_across_result_pages(self):
        for index in range(56):
            path = paths.MEDIA_DIR / f"sequential-roam-{index}.png"
            Image.new("RGB", (80, 120), (10 + index, 50, 70)).save(path)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, "image",
                                       path.stat().st_size, 80, 120, imported_at="2001-01-01")
            self.addCleanup(self.db.delete_media, mid)
            generate_thumbnail(path, "image", mid)
        self.js("location.hash='#browse?page=1'")
        self.wait_js("document.querySelector('.page-count')?.textContent==='2 / 2' && document.querySelectorAll('.media-card').length===1")
        self.pointer_click('[data-action=roam-read-current]')
        self.wait_js("document.querySelector('.roam-reader-count').textContent==='61 / 61' && !document.querySelector('#roam-reader[aria-busy=true]')")
        last = self.js("return document.querySelector('.roam-reader-name').textContent")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Left)
        self.wait_js("document.querySelector('.roam-reader-count').textContent==='60 / 61' && !document.querySelector('#roam-reader[aria-busy=true]')")
        self.assertNotEqual(self.js("return document.querySelector('.roam-reader-name').textContent"), last)
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js("document.querySelector('.roam-reader-count').textContent==='61 / 61' && !document.querySelector('#roam-reader[aria-busy=true]')")
        self.assertEqual(self.js("return document.querySelector('.roam-reader-name').textContent"), last)
        self.pointer_click('[data-reader=close]')
        self.wait_js("!document.querySelector('#roam-reader').open && location.hash.includes('page=1')")

    def test_roaming_paints_existing_page_before_query_and_keeps_its_cards(self):
        self.js("""const fetchPage=window.fetch.bind(window);
            let release;
            const hold=new Promise(resolve=>{ release=resolve; });
            window.fetch=async (url,...args)=>{
                if(!String(url).startsWith('/api/media?'))return fetchPage(url,...args);
                window.releaseMedia=()=>{window.fetch=fetchPage;release()};
                await hold;
                const response=await fetchPage(url,...args);
                const json=response.json.bind(response);
                response.json=async()=>{const data=await json();setTimeout(()=>window.mediaValidated=true,0);return data};
                return response;
            };
            location.hash='#browse';""")
        self.wait_js("window.releaseMedia && document.querySelector('.roam-preview-box img[data-roam-poster]')?.naturalWidth>0")
        self.js("window.painted=document.querySelector('.roam-preview-box img[data-roam-poster]'); releaseMedia();")
        self.wait_js("window.mediaValidated")
        self.assertTrue(self.js("return painted.isConnected && document.querySelectorAll('.media-card').length===5"))
        self.assertFalse(self.js("return performance.getEntriesByType('resource').some(r=>r.name.includes('/preview/'))"))

    def test_roaming_upgrades_only_visible_posters_after_first_paint(self):
        preview = self.service.preview
        release = threading.Event()
        started = []
        def hold(row):
            started.append(row['id'])
            release.wait(8)
            return preview(row)
        for i in range(30):
            path = paths.MEDIA_DIR / f'roam-poster-test-{i}.png'
            Image.new('RGB', (640, 900), '#a3ba79').save(path)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, 'image', path.stat().st_size, 640, 900)
            self.addCleanup(self.db.delete_media, mid)
            generate_thumbnail(path, 'image', mid)
        with patch.object(self.service, 'preview', side_effect=hold):
            try:
                self.js("""location.hash='browse?'+new URLSearchParams({spec:JSON.stringify({keyword:'roam-poster-test'})})""")
                self.wait_js("document.querySelectorAll('.media-card').length===30 && document.querySelector('[data-roam-poster]')?.naturalWidth>0")
                geometry = """return [...document.querySelectorAll('.card-preview')].map(node=>{
                    const {x,y,width,height}=node.getBoundingClientRect();return [x,y,width,height]})"""
                before = self.js(geometry)
                deadline = time.monotonic() + 4
                while not started and time.monotonic() < deadline:
                    QTest.qWait(20)
                    time.sleep(.015)  # Let the same-process HTTP worker accept the request.
                self.assertGreaterEqual(len(started), 1)
                self.assertLessEqual(len(started), 2)
                self.assertTrue(self.js("""return [...document.querySelectorAll('[data-roam-poster]')].some(img=>
                    img.naturalWidth && img.getBoundingClientRect().top<innerHeight)"""))
                self.assertFalse(self.js("return !!document.querySelector('.card-preview img[src^=\"/preview/\"]')"))
            finally:
                release.set()
            self.wait_js("""[...document.querySelectorAll('.card-preview img')].filter(img=>{
                const r=img.getBoundingClientRect();return r.top<innerHeight && r.bottom>0
            }).every(img=>img.src.includes('/preview/') && img.naturalWidth===640)""")
            self.assertLess(len(started), 30)
            for a,b in zip(before, self.js(geometry)):
                for x,y in zip(a,b): self.assertAlmostEqual(x, y, delta=2)

    def test_roaming_visible_gifs_play_and_release_without_hover(self):
        from src import settings
        prefix = 'visible-motion-fixture'
        for i in range(24):
            path = paths.MEDIA_DIR / f'{prefix}-{i:02}.gif'
            frames = [Image.new('RGB', (90, 120), color) for color in ('red', 'blue')]
            frames[0].save(path, save_all=True, append_images=frames[1:], duration=160, loop=0)
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, 'animation', path.stat().st_size, 90, 120)
            self.addCleanup(self.db.delete_media, mid)
            Image.new('RGB', (90,120), 'gray').save(paths.THUMBS_DIR / f'{mid}.jpg')
        with patch.dict(settings.load(), {'roam_trigger':'visible', 'roam_video':False}):
            self.page.triggerAction(QWebEnginePage.WebAction.Reload)
            self.wait_js("document.querySelector('[data-type=animation] small')?.textContent==='24'")
            self.js(f"location.hash='browse?'+new URLSearchParams({{spec:JSON.stringify({{keyword:'{prefix}'}})}})")
            self.wait_js("document.querySelectorAll('.media-card').length===24")
            self.js("document.querySelector('[data-type=image]').click()")
            self.wait_js("document.querySelector('[data-type=image]').classList.contains('active') && !document.querySelector('.media-card')")
            self.js("document.querySelector('[data-type=animation]').click()")
            playing = 'img[src^="/media/"]'
            self.wait_js(f"document.querySelectorAll('.media-card').length===24 && document.querySelector('.media-card {playing}')")
            self.assertLess(self.js(f"return document.querySelectorAll('.media-card {playing}').length"), 24)
            self.js("""window.card=document.querySelector('.media-card');
                card.scrollIntoView({block:'center'});""")
            self.wait_js(f"card.querySelector('{playing}')?.naturalWidth===90")
            x,y=self.js(f"""const r=card.querySelector('{playing}').getBoundingClientRect();
                return [Math.round(r.x+r.width/2),Math.round(r.y+r.height/2)]""")
            colors=set()
            deadline=time.monotonic()+3
            while len(colors)<2 and time.monotonic()<deadline:
                pixel=self.view.grab().toImage().pixelColor(x,y)
                if pixel.red()>200 and pixel.blue()<50: colors.add('red')
                if pixel.blue()>200 and pixel.red()<50: colors.add('blue')
                QTest.qWait(40)
            self.assertEqual(colors, {'red','blue'}, 'The visible GIF must display both frames without a pointer event')
            self.js(f"""window.oldMotion=card.querySelector('{playing}');
                window.scrollTo(0,document.body.scrollHeight);""")
            self.wait_js("!oldMotion.isConnected && !oldMotion.hasAttribute('src')")
            self.js("card.scrollIntoView({block:'center'})")
            self.wait_js(f"card.querySelector('{playing}')?.naturalWidth===90")
            self.js("card.querySelector('[data-open]').click()")
            self.wait_js(f"document.querySelector('#detail').open && !document.querySelector('.media-card {playing}') && document.querySelector('.detail-preview img')?.naturalWidth===90")
            self.js("document.querySelector('[data-action=edit-detail]').click()")
            self.wait_js(f"document.querySelector('.editor-preview img')?.naturalWidth===90 && !document.querySelector('.media-card {playing}')")

    def test_animations_hover_in_roaming_and_play_in_reader(self):
        import subprocess
        ffmpeg = paths.find_tool('ffmpeg')
        if not ffmpeg:
            self.skipTest('MP4 fixture needs ffmpeg')
        clip = paths.MEDIA_DIR / 'motion-container-fixture.mp4'
        subprocess.run([ffmpeg, '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'color=c=blue:s=64x48:r=8:d=2', '-c:v', 'libvpx-vp9', str(clip)],
                       check=True, timeout=20)
        drawing = paths.MEDIA_DIR / 'motion-container-fixture.webp'
        colors = [Image.new('RGB', (64, 48), color) for color in ('red', 'blue')]
        colors[0].save(drawing, save_all=True, append_images=colors[1:], duration=160, loop=0)
        ids=[]
        gif = drawing.with_suffix('.gif')
        colors[0].save(gif, save_all=True, append_images=colors[1:], duration=160, loop=0)
        for path in (clip, drawing, gif):
            mid=self.db.insert_media(path.name, paths.to_rel(path), path.name, 'animation', path.stat().st_size, 64, 48)
            self.addCleanup(self.db.delete_media, mid)
            colors[0].save(paths.THUMBS_DIR / f'{mid}.jpg')
            ids.append(mid)
        self.js("location.hash='browse?'+new URLSearchParams({spec:JSON.stringify({keyword:'motion-container-fixture'})})")
        self.wait_js("document.querySelectorAll('.media-card').length===3 && !document.querySelector('#media-grid[aria-busy]')")
        QTest.qWait(200)
        self.assertFalse(self.js("""return !!document.querySelector('.media-card [src^="/media/"]')"""))
        for mid in reversed(ids):
            self.js(f"""window.tile=document.querySelector('.media-card[data-id="{mid}"]');
                tile.dispatchEvent(new PointerEvent('pointerover',{{bubbles:true,pointerType:'mouse'}}));""")
            if mid == ids[0]:
                self.wait_js("tile.querySelector('video')?.currentTime>0")
                self.assertTrue(self.js("const v=tile.querySelector('video');return v.muted && v.loop && v.playsInline"))
                break
            self.wait_js(f"""tile.querySelector('img[src="/media/{mid}"]')?.naturalWidth===64""")
            self.js(f"""window.oldMotion=tile.querySelector('img[src="/media/{mid}"]');
                tile.dispatchEvent(new PointerEvent('pointerout',{{bubbles:true,pointerType:'mouse'}}));""")
            self.wait_js("!oldMotion.isConnected && !oldMotion.hasAttribute('src')")
        self.js(f"window.tileVideo=tile.querySelector('video');document.querySelector('[data-open=\"{ids[0]}\"]').click()")
        self.wait_js("!tileVideo.isConnected && !tileVideo.hasAttribute('src') && document.querySelector('.detail-preview video')?.currentTime>0")
        self.js("document.querySelector('[data-action=edit-detail]').click()")
        self.wait_js("document.querySelector('.editor-preview video')?.currentTime>0")
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.wait_js("!document.querySelector('.editor-preview') && !location.hash.startsWith('#edit')")
        gid=self.db.create_group('Animation reader fixture', ids[:2])
        self.addCleanup(self.db.delete_group, gid)
        self.js(f"location.hash='library?item={gid}'")
        self.wait_js("document.querySelector('.vertical-pages')")
        self.js("document.querySelector('[data-group-mode=list]').click();")
        self.wait_js("document.querySelector('#group-browser').open && document.querySelectorAll('.group-table tr td:nth-child(3)').length===2")
        self.assertEqual(self.js("return [...document.querySelectorAll('.group-table tr td:nth-child(3)')].map(cell=>cell.textContent)"), ['动图','动图'])
        self.js("document.querySelector('[data-group-mode=double]').click()")
        self.wait_js("document.querySelector('.reader-page video.playing-animation')?.currentTime>0 && document.querySelector('.reader-page img.playing-animation.ready')?.naturalWidth===64")

    def test_roaming_sort_arrow_alignment(self):
        for width, sort in [(1280, 'newest'), (390, 'size')]:
            self.view.resize(width,800)
            self.js(f"const select=document.querySelector('#sort');select.value='{sort}';select.dispatchEvent(new Event('change',{{bubbles:true}}))")
            self.wait_js(f"innerWidth==={width} && document.querySelector('.view-options .select-value').textContent===document.querySelector('#sort').selectedOptions[0].text")
            gaps = self.js("""const value=document.querySelector('.view-options .select-value');
                const text=document.createRange();text.selectNodeContents(value);
                const box=s=>document.querySelector(s).getBoundingClientRect();
                return [box('.view-options .select-arrow').left-text.getBoundingClientRect().right,
                        box('#grid-view').left-box('.view-options .select-trigger').right,
                        value.scrollWidth-value.clientWidth]""")
            self.assertTrue(0 <= gaps[0] <= 12, gaps)
            self.assertTrue(0 <= gaps[1] <= 8, gaps)
            self.assertEqual(gaps[2], 0)
            self.js("document.querySelector('#list-view').click()")
            self.wait_js("document.querySelector('#media-grid.list .media-card')")
            self.js("document.querySelector('#grid-view').click()")
            self.wait_js("document.querySelector('#media-grid:not(.list) .media-card')")
        self.view.resize(1280,800)
        self.js("location.hash='#browse';")
        self.wait_js("document.body.classList.contains('browsing')")
        positions = self.js("const trigger=document.querySelector('.view-options .select-trigger').getBoundingClientRect();const value=document.querySelector('.view-options .select-value').getBoundingClientRect();const arrow=document.querySelector('.view-options .select-arrow').getBoundingClientRect();return {center:Math.abs((arrow.top+arrow.bottom-trigger.top-trigger.bottom)/2),right:trigger.right-arrow.right,gap:arrow.left-value.right};")
        self.assertLess(positions["center"], 3)
        self.assertGreater(positions["right"], 5)
        self.assertLess(positions["right"], 18)
        self.assertGreater(positions["gap"], 5)

    def test_recommended_media_plays_on_appearance_and_releases_on_navigation(self):
        import subprocess
        import wave
        from urllib.parse import urlencode
        from src import settings
        ffmpeg = paths.find_tool('ffmpeg')
        if not ffmpeg:
            self.skipTest('Video fixture needs ffmpeg')
        self.addCleanup(settings.save, dict(settings.load()))
        clip = paths.MEDIA_DIR / 'walk-autoplay.mp4'
        subprocess.run([ffmpeg, '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'color=c=teal:s=80x48:r=8:d=3', '-c:v', 'libvpx-vp9', str(clip)],
                       check=True, timeout=20)
        sound = clip.with_suffix('.wav')
        with wave.open(str(sound), 'wb') as out:
            out.setparams((1, 2, 8000, 0, 'NONE', ''))
            out.writeframes(bytes(48000))
        motion = clip.with_suffix('.webp')
        frames = [Image.new('RGB', (80, 48), color) for color in ('red', 'blue')]
        frames[0].save(motion, save_all=True, append_images=frames[1:], duration=160, loop=0)
        movie_loop = clip.with_stem('walk-autoplay-loop')
        movie_loop.write_bytes(clip.read_bytes())
        ids = []
        for path, kind in [(clip, 'video'), (sound, 'audio'), (motion, 'animation'), (movie_loop, 'animation')]:
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, kind, path.stat().st_size)
            self.addCleanup(self.db.delete_media, mid)
            frames[0].save(paths.THUMBS_DIR / f'{mid}.jpg')
            ids.append(mid)

        spec = {'mode':'walk', 'q':'walk-autoplay', 'seed':5, 'lead':ids}
        # Model a browser requiring a gesture for sound, but exercise the real decoder and controls.
        self.js("""const play=HTMLMediaElement.prototype.play;
            HTMLMediaElement.prototype.play=function(){
                if(this.matches('video[data-walk-player]') && !this.muted)
                    return Promise.reject(new DOMException('Test policy','NotAllowedError'));
                if(this.matches('audio[data-walk-player]') && !window.denied){
                    window.denied=true;return Promise.reject(new DOMException('Test policy','NotAllowedError'));
                }
                return play.call(this);
            }""")
        self.js(f"location.hash='roam?'+new URLSearchParams({{spec:JSON.stringify({json.dumps(spec)})}})")
        player = "document.querySelector('[data-walk-player]')"
        self.wait_js(f"{player}?.readyState>=1")
        self.wait_js(f"{player}.muted && {player}.currentTime>0")
        self.assertTrue(self.js("return !document.querySelector('.rv-queue :is(audio,video,img[src^=\"/media/\"])')"))
        self.js("""window.spacer=document.createElement('div');spacer.style.height='150vh';
            document.querySelector('.rv-walk').after(spacer);window.scrollTo(0,document.body.scrollHeight)""")
        self.wait_js(f"{player}.paused && {player}.getBoundingClientRect().bottom<=0")
        self.js("spacer.remove();window.scrollTo(0,0)")
        self.wait_js(f"!{player}.paused")
        self.js(f"window.firstPlayer={player};firstPlayer.pause();document.querySelector('.rv-walk-actions [data-rindex]').click()")
        self.wait_js("document.querySelector('#roam-reader[aria-busy=false]')?.open")
        self.js("document.querySelector('[data-reader=close]').click()")
        self.wait_js("!document.querySelector('#roam-reader').open && !history.state?.roamReader")
        self.assertTrue(self.js("return firstPlayer.paused"))
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js(f"window.denied && {player}?.paused && {player}.controls")
        self.assertTrue(self.js("return !firstPlayer.isConnected && !firstPlayer.hasAttribute('src')"))
        self.js(f"window.song={player};song.play()")
        self.wait_js("song.currentTime>0")
        self.js("document.querySelector('.rv-walk-actions [data-rindex]').click()")
        self.wait_js("document.querySelector('#roam-reader').open && song.paused")
        self.js("document.querySelector('[data-reader=close]').click()")
        self.wait_js("!history.state?.roamReader && !song.paused")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js(f"document.querySelector('.rv-walk-frame img.playing-animation.ready[src=\"/media/{ids[2]}\"]')")
        self.assertTrue(self.js("return song.paused && !song.hasAttribute('src')"))
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js(f"{player}?.currentTime>0 && {player}.muted && {player}.loop")
        self.js(f"window.lastPlayer={player};location.hash='library'")
        self.wait_js("document.body.dataset.page==='library' && lastPlayer.paused && !lastPlayer.hasAttribute('src')")

        for enabled, video in [(False,True), (True,False)]:
            settings.save({**settings.load(), 'roam_enabled':enabled, 'roam_video':video, 'roam_volume':42})
            url = self.url + f'?autoplay-off={enabled}#roam?' + urlencode({'spec':json.dumps(spec)})
            self.page.setUrl(QUrl(url))
            self.wait_js(f"location.search==='?autoplay-off={enabled}' && {player}?.readyState>=1 && {player}.volume===0.42")
            self.assertTrue(self.js(f"return {player}.controls && {player}.paused && {player}.currentTime===0"))

    def test_visible_trigger_applies_to_audio_video_animations_and_group_members(self):
        import subprocess
        import wave
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        ffmpeg = paths.find_tool('ffmpeg')
        if not ffmpeg:
            self.skipTest('Video fixtures need ffmpeg')
        prefix = 'viewport-trigger'
        clip = paths.MEDIA_DIR / (prefix + '.mp4')
        subprocess.run([ffmpeg, '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'color=c=green:s=64x48:r=8:d=2', '-c:v', 'libvpx-vp9', str(clip)],
                       check=True, timeout=20)
        animated_clip = clip.with_stem(prefix + '-loop')
        animated_clip.write_bytes(clip.read_bytes())
        sound = clip.with_suffix('.wav')
        with wave.open(str(sound), 'wb') as out:
            out.setparams((1, 2, 8000, 0, 'NONE', ''))
            out.writeframes(bytes(32000))
        image = clip.with_suffix('.webp')
        frames = [Image.new('RGB', (64,48), color) for color in ('red','blue')]
        frames[0].save(image, save_all=True, append_images=frames[1:], duration=160, loop=0)

        def register(path, kind):
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, kind, path.stat().st_size)
            self.addCleanup(self.db.delete_media, mid)
            frames[0].save(paths.THUMBS_DIR / f'{mid}.jpg')
            return mid

        movie = register(clip, 'video')
        song = register(sound, 'audio')
        loop = register(animated_clip, 'animation')
        group = self.db.create_group(prefix + '-group', [register(image, 'animation')])
        self.addCleanup(self.db.delete_group, group)

        def open_settings():
            self.js("location.hash='settings'")
            self.wait_js("document.querySelector('[name=roam_trigger]')")

        def change(name, value):
            self.js(f"""const el=document.querySelector('[name={name}]');
                if(el.type==='checkbox')el.checked={json.dumps(value)};else el.value={json.dumps(value)};
                el.dispatchEvent(new Event('change',{{bubbles:true}}));""")
            deadline = time.monotonic()+3
            while settings.get(name) != value and time.monotonic() < deadline:
                QTest.qWait(25)
            self.assertEqual(settings.get(name), value, name)

        def browse():
            self.js(f"location.hash='browse?'+new URLSearchParams({{spec:JSON.stringify({{keyword:'{prefix}'}})}})")
            self.wait_js("document.body.dataset.page==='browse' && document.querySelectorAll('.media-card').length===4 && !document.querySelector('#media-grid[aria-busy]')")

        def stream(mid, tag):
            return f"""document.querySelector('.media-card[data-id="{mid}"] .roam-frame {tag}')"""

        self.view.resize(1500, 1000)
        self.wait_js("innerWidth===1500 && innerHeight===1000")
        self.pointer_click('[data-route=settings]')
        self.wait_js("document.querySelector('[name=roam_trigger]')")
        self.assertEqual(self.js("return document.querySelector('[name=roam_trigger]').value"),'hover')
        change('roam_trigger', 'visible')
        change('roam_muted', True)
        self.assertTrue(self.js("return document.querySelector('[name=roam_delay_ms]').matches(':disabled')"))
        browse()
        for mid, kind in ((movie,'video'),(song,'audio'),(loop,'video')):
            self.js(f"""document.querySelector('.media-card[data-id="{mid}"]').scrollIntoView({{block:'center'}})""")
            self.wait_js(stream(mid, kind) + '?.currentTime>0')
        self.js(f"""document.querySelector('.media-card[data-id="{group}"]').scrollIntoView({{block:'center'}})""")
        self.wait_js(stream(group, 'img') + '?.naturalWidth===64')
        self.js(f"window.previousStream={stream(group, 'img')};location.hash='settings'")
        self.wait_js("!previousStream.isConnected && !previousStream.hasAttribute('src')")
        self.wait_js("document.querySelector('[name=roam_audio]')")
        change('roam_audio', False)
        change('roam_animation', False)
        browse()
        self.wait_js(stream(movie, 'video') + '?.currentTime>0')
        self.assertFalse(self.js(f"""return !!({stream(song, 'audio')} || {stream(loop, 'video')} ||
            document.querySelector('.media-card[data-id="{group}"] img[src^="/media/"]'));"""))
        open_settings()
        change('roam_enabled', False)
        browse()
        QTest.qWait(300)
        self.assertFalse(self.js("return !!document.querySelector('.roam-frame')"))

    def test_roaming_hover_plays_streams_cycles_group_and_releases_player(self):
        import subprocess
        import wave
        ffmpeg = paths.find_tool('ffmpeg')
        if not ffmpeg:
            self.skipTest('Video fixture needs the optional ffmpeg tool')
        audio = paths.MEDIA_DIR / 'hover.wav'
        with wave.open(str(audio), 'wb') as output:
            output.setparams((1, 2, 8000, 0, 'NONE', ''))
            output.writeframes(bytes(8000 * 2 * 5))
        video = paths.MEDIA_DIR / 'hover.webm'
        subprocess.run([ffmpeg, '-y', '-v', 'error', '-f', 'lavfi', '-i',
                        'color=c=blue:s=64x48:r=8:d=5', '-c:v', 'libvpx', str(video)],
                       check=True, timeout=20)
        def register(path, kind):
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, kind, path.stat().st_size)
            self.addCleanup(self.db.delete_media, mid)
            Image.new('RGB', (64,48), 'blue').save(paths.THUMBS_DIR / f'{mid}.jpg')
            return mid
        song = register(audio, 'audio')
        movie = register(video, 'video')
        grouped_song = audio.with_name('group-hover.wav')
        grouped_song.write_bytes(audio.read_bytes())
        grouped_movie = video.with_name('group-hover.webm')
        grouped_movie.write_bytes(video.read_bytes())
        gid = self.db.create_group('Hover slideshow', [register(grouped_song,'audio'),register(grouped_movie,'video')])
        self.addCleanup(self.db.delete_group, gid)

        def hover(mid):
            x,y = self.js(f"""const card=document.querySelector('.media-card[data-id="{mid}"]');
                card.scrollIntoView({{block:'center'}}); const r=card.querySelector('.card-preview').getBoundingClientRect();
                return [r.x+r.width/2,r.y+r.height/2];""")
            QTest.mouseMove(self.view.focusProxy(),QPoint(round(x),round(y)))
        self.open_roaming_grid()
        self.wait_js(f"""document.body.classList.contains('browsing') && document.querySelector('.media-card[data-id="{gid}"]')""")
        # Column balancing moves the hit targets until the fixture's posters have loaded.
        self.js("document.querySelectorAll('.card-preview img').forEach(img=>img.loading='eager');")
        self.wait_js("[...document.querySelectorAll('.card-preview img')].every(img=>img.complete)")
        self.assertFalse(self.js("return !!document.querySelector('.roam-frame audio,.roam-frame video')"))
        for mid,kind in ((song,'audio'),(movie,'video'),(gid,'audio')):
            hover(mid)
            self.wait_js(f"""document.querySelector('.media-card[data-id="{mid}"] .roam-frame {kind}')?.currentTime>0""")
            self.assertEqual(self.js("return document.querySelectorAll('.roam-frame').length;"),1)
            self.assertFalse(self.js("return !!document.querySelector('.roam-tools .playback-loop');"))
            if kind == 'video':
                self.assertNotEqual(self.js("return getComputedStyle(document.querySelector('.roam-frame video')).transform;"), 'none')
            if mid == song:
                self.assertTrue(self.js("return document.querySelector('.roam-frame audio').loop"))
                self.js("const p=document.querySelector('.roam-frame audio');p.currentTime=p.duration-0.1;")
                self.wait_js("document.querySelector('.roam-frame audio').currentTime<1 && !document.querySelector('.roam-frame audio').paused")
        self.pointer_click('.roam-prev')
        self.wait_js("document.querySelector('.roam-member')?.textContent.startsWith('2/2') && document.querySelector('.roam-frame video')?.currentTime>0")
        self.pointer_click('.roam-next')
        self.wait_js("document.querySelector('.roam-member')?.textContent.startsWith('1/2')")
        self.wait_js("document.querySelector('.roam-member')?.textContent.startsWith('2/2') && document.querySelector('.roam-frame video')?.currentTime>0")
        self.wait_js("document.querySelector('.roam-member')?.textContent.startsWith('1/2') && document.querySelector('.roam-frame audio')?.currentTime>0")
        self.js("window.oldPlayer=document.querySelector('.roam-frame audio');")
        QTest.mouseMove(self.view.focusProxy(),QPoint(14,14))
        self.wait_js("!document.querySelector('.roam-frame') && oldPlayer.paused && !oldPlayer.hasAttribute('src')")
        # Simulate a browser declining the initial audible play, then use the real player.
        self.js("""const nativePlay=HTMLMediaElement.prototype.play;
            HTMLMediaElement.prototype.play=function(){
                HTMLMediaElement.prototype.play=nativePlay;
                return Promise.reject(new DOMException('User gesture required','NotAllowedError'));
            };""")
        hover(song)
        self.wait_js("document.querySelector('.roam-sound')")
        self.pointer_click('.roam-sound')
        self.wait_js("document.querySelector('.roam-frame audio')?.currentTime>0")
        self.assertFalse(self.js("return document.querySelector('#detail').open;"))
        self.js(f"""document.querySelector('[data-open="{song}"]').click();""")
        self.wait_js("document.querySelector('#detail').open && !document.querySelector('.roam-frame')")
        self.assertFalse(self.js("return !!document.querySelector('#detail .playback-loop')"))
        self.wait_js("document.querySelector('.detail-preview audio').loop")
        self.js("document.querySelector('[data-action=edit-detail]').click();")
        self.wait_js("document.querySelector('.editor-preview audio')")
        self.pointer_click('#editor-page .playback-loop')
        self.wait_js("document.querySelector('.editor-preview audio').loop")
        self.js("document.querySelector('[data-editor=cancel]').click();")
        self.wait_js("!location.hash.startsWith('#edit')")

    def test_roaming_large_image_group_loads_the_next_page_on_demand(self):
        self.js("location.hash='#browse';")
        self.wait_js("document.body.classList.contains('browsing')")
        self.js("""const schedule=window.setTimeout;
            window.setTimeout=(callback,delay,...args)=>delay===3000
                ? (window.nextSlide=callback,0) : schedule(callback,delay,...args);""")
        self.js(f"""document.querySelector('.media-card[data-id="{self.gid}"]').dispatchEvent(
            new PointerEvent('pointerover',{{pointerType:'mouse',bubbles:true}}));""")
        self.wait_js("document.querySelector('.roam-frame img')?.naturalWidth>0 && window.nextSlide")
        for label, direction in (('上一个组成员', -1), ('下一个组成员', 1)):
            with self.subTest(control=label):
                # Inspect the drawn chevron. A photo placeholder also has a visible SVG.
                self.assertEqual(self.js(f"""
                    const path=document.querySelector('.roam-tools [aria-label="{label}"] svg path');
                    if(!path || !path.getBoundingClientRect().width || getComputedStyle(path).stroke==='none')return 0;
                    const length=path.getTotalLength(), tip=path.getPointAtLength(length/2).x;
                    const first=path.getPointAtLength(0).x, last=path.getPointAtLength(length).x;
                    if(tip<Math.min(first,last))return -1;
                    return tip>Math.max(first,last) ? 1 : 0;
                """), direction)
        self.js("for(let i=0;i<12;i++)window.nextSlide();")
        self.wait_js(f"""document.querySelector('.roam-frame img')?.src.endsWith('/preview/{self.members[12]}')
                          && document.querySelector('.roam-member').textContent.startsWith('13/65')""")
        self.js("document.querySelector('.roam-prev').click();document.querySelector('.roam-next').click();")
        self.wait_js("document.querySelector('.roam-member').textContent.startsWith('13/65')")
        self.js("document.querySelector('.roam-prev').click();")
        self.wait_js(f"""document.querySelector('.roam-member').textContent.startsWith('12/65')
                          && document.querySelector('.roam-frame img')?.src.endsWith('/preview/{self.members[11]}')""")
        self.js("document.querySelector('.roam-next').click();")
        self.wait_js(f"""document.querySelector('.roam-member').textContent.startsWith('13/65')
                          && document.querySelector('.roam-frame img')?.src.endsWith('/preview/{self.members[12]}')""")
        self.js("document.querySelector('[data-route=library]').click();")
        self.wait_js("document.body.dataset.page==='library' && !document.querySelector('.roam-frame')")

    def test_other_file_has_its_own_icon_on_card_and_in_detail(self):
        source = paths.MEDIA_DIR / 'example-file.txt'
        source.write_text('Synthetic text attachment', encoding='utf-8')
        self.addCleanup(source.unlink)
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, 'other', source.stat().st_size)
        self.addCleanup(self.db.delete_media, mid)
        self.page.triggerAction(QWebEnginePage.WebAction.Reload)
        card = f'.media-card[data-id="{mid}"]'
        self.wait_js(f"""document.querySelector('{card} .placeholder svg')?.childElementCount>0""")
        file_icon = self.js(f"""return document.querySelector('{card} .placeholder svg').innerHTML;""")
        image_icon = self.js(f"""return document.querySelector('.media-card[data-id="{self.single}"] .placeholder svg').innerHTML;""")
        self.assertNotEqual(file_icon, image_icon)
        self.assertEqual(self.js(f"""return document.querySelector('{card} .card-type svg').innerHTML;"""), file_icon)
        self.js(f"""document.querySelector('{card} .card-preview').click();""")
        self.wait_js("document.querySelector('#detail').open && document.querySelector('.detail-preview svg')")
        self.assertEqual(self.js("return document.querySelector('.detail-preview svg').innerHTML;"), file_icon)

    def test_settings_show_when_icon_retry_is_needed(self):
        counts = dict(total=5, failed=2, pending=1, active=False)
        get, post = self.service.get, self.service.post
        def get_status(route, query):
            return dict(counts) if route == '/api/icons/status' else get(route, query)
        def retry(route, body):
            if route == '/api/icons/refresh':
                self.assertFalse(body['all'])
                counts['failed'] = 0
                return {}
            return post(route, body)
        with patch.object(self.service, 'get', get_status), patch.object(self.service, 'post', retry):
            self.js("document.querySelector('[data-route=settings]').click();")
            self.wait_js("document.querySelector('#settings-icons')?.textContent.includes('获取失败 2 个')")
            self.assertIn('待获取 1 个', self.js("return document.querySelector('#settings-icons').textContent"))
            self.js("document.querySelector('[data-action=icons-failed]').click()")
            self.wait_js("document.querySelector('#settings-icons').textContent.includes('没有获取失败')")
            self.assertTrue(self.js("return document.querySelector('[data-action=icons-failed]').disabled"))
            self.assertFalse(self.js("return document.querySelector('[data-action=icons-all]').disabled"))
            self.wait_js("document.querySelector('#settings-files').textContent.includes('缺失缩略图')")
            self.wait_js("document.querySelector('#settings-logs').textContent.includes('日志占用')")

    def test_sidebar_displays_disk_allocation_separately_from_original_sizes(self):
        self.wait_js("document.querySelector('#disk-usage').textContent.startsWith('磁盘占用 ')")
        self.assertIn('原始大小', self.js("return document.querySelector('#storage-info').textContent"))
        self.assertTrue(self.js("return document.querySelector('#disk-usage').getBoundingClientRect().height > 0"))
        self.view.resize(700, 700)
        self.wait_js("innerWidth <= 900 && document.querySelector('#disk-usage').getBoundingClientRect().height > 0")

    def test_mobile_smart_storage_detail_and_offline_copy(self):
        from src import settings
        from src.web.server import Handler
        self.addCleanup(self.service.storage.request)
        self.addCleanup(settings.save, dict(settings.load()))
        pic = Image.radial_gradient("L").resize((460, 280))
        source = paths.MEDIA_DIR / "渐变色练习.png"
        Image.merge("RGB", (pic, pic.point(lambda v: 210-v//2), pic.point(lambda v: 230-v//4))).save(
            source, compress_level=0)
        mid = self.db.insert_media(source.name, paths.to_rel(source), source.name, "image", source.stat().st_size, 460, 280)
        self.addCleanup(source.unlink, missing_ok=True)
        self.addCleanup(source.with_suffix(".webp").unlink, missing_ok=True)
        self.addCleanup(self.db.delete_media, mid)
        generate_thumbnail(source, "image", mid)
        self.service.post("/api/settings", dict(media_encoding="smart", encoding_confirmed=True))
        end = time.monotonic()+15
        while not self.db.get_media(mid)["lossy_size"] or self.db.get_media(mid)["lossy_pending"]:
            self.assertLess(time.monotonic(), end, self.service.storage.snapshot())
            time.sleep(.04)
        self.service.post("/api/settings", dict(media_encoding="original"))
        original = Handler.dispatch
        scope = {}
        def dispatch(handler, write):
            if handler.path == "/phone/progress":
                handler.rfile.read(int(handler.headers.get("Content-Length", 0)))
                return handler.json({"text":""})
            if handler.path == "/phone/state":
                return handler.json({"scope":scope})
            if handler.path == "/phone/scope":
                scope.update(json.loads(handler.rfile.read(int(handler.headers["Content-Length"]))))
                return handler.json({})
            return original(handler, write)
        with patch.object(Handler, 'dispatch', dispatch):
            self.profile.setHttpUserAgent(self.profile.httpUserAgent() + ' MediaFilesManagerAndroid/1')
            self.view.resize(390,844)
            self.page.setUrl(QUrl(self.url+f"?phone=1#library?item={mid}"))
            self.wait_js("document.querySelector('#detail[open] [data-action=phone-save]')")
            self.wait_js("document.querySelector('#detail .detail-preview img')?.naturalWidth===460")
            self.assertTrue(self.js("return document.querySelector('.detail-meta').textContent.includes('已无损转换为 WebP')"))
            self.assertFalse(self.js("return !document.querySelector('#toast').hidden && document.querySelector('#toast').classList.contains('error')"))
            self.js("document.querySelector('.detail-meta').scrollIntoView({block:'center'})")
            self.layout_guide_shot('phoneLibrary-2')
            self.js("document.querySelector('#detail .detail-preview').scrollIntoView({block:'start'})")
            self.layout_guide_shot('phoneOffline-2')
            self.js("document.querySelector('[data-action=phone-save]').click()")
            self.wait_js("document.querySelector('#toast').textContent.includes('离线保存范围')")
            self.assertIn(mid,scope['items'])

    def test_smart_storage_preview_confirm_and_pixel_review(self):
        from src import settings
        original = dict(settings.load())
        self.addCleanup(self.service.storage.request)
        self.addCleanup(settings.save, original)
        self.js("document.querySelector('[data-route=settings]').click()")
        self.wait_js("document.querySelector('#storage-pause') && !document.querySelector('#storage-pause').disabled")
        self.js("document.querySelector('#storage-pause').click()")
        self.wait_js("document.querySelector('#storage-pause').textContent==='继续整理'")
        self.assertTrue(settings.get('storage_paused'))
        # Only synthetic fixtures in test_support's temporary library.
        for ext in ('png','webp'):
            path = paths.MEDIA_DIR / ('灰阶练习.png' if ext == 'png' else '渐变色样.webp')
            pic = Image.linear_gradient('L').resize((540, 380)).convert('RGB')
            pic.save(path, **({'lossless':True} if ext == 'webp' else {'compress_level':0}))
            mid = self.db.insert_media(path.name, paths.to_rel(path), path.name, 'image', path.stat().st_size, 540, 380)
            # A detail download can still hold a Windows file handle until
            # the shared server has drained its requests in tearDownClass.
            self.addClassCleanup(path.unlink, missing_ok=True)
            self.addCleanup(self.db.delete_media, mid)
            generate_thumbnail(path, 'image', mid)
        extra = paths.MEDIA_DIR / '有分辨率信息.png'
        Image.new('RGB', (180, 120), 'blue').save(extra, dpi=(96, 96), compress_level=0)
        mid = self.db.insert_media(extra.name, paths.to_rel(extra), extra.name, 'image', extra.stat().st_size, 180, 120)
        self.addClassCleanup(extra.unlink, missing_ok=True)
        self.addCleanup(self.db.delete_media, mid)
        self.js("""const sel=document.querySelector('#storage-encoding');sel.value='smart';sel.dispatchEvent(new Event('change'));
            document.querySelector('#storage-options').scrollIntoView({block:'center'});
            document.querySelector('#storage-estimate').click()""")
        self.wait_js("document.querySelector('#storage-estimate-status').textContent.includes('无法保留附加信息')")
        self.assertIn('预计文件', self.js("return document.querySelector('#storage-estimate-status').textContent"))
        self.assertEqual(settings.get('media_encoding'), 'original')
        self.layout_guide_shot('smartStorage-1', '#storage-options')
        self.js("""const sel=document.querySelector('#storage-encoding');sel.value='compact';sel.dispatchEvent(new Event('change'));
            document.querySelector('#storage-estimate').click()""")
        self.wait_js("document.querySelector('#storage-estimate-status').textContent.includes('极致节省')")
        self.js("document.querySelector('#storage-apply').click()")
        self.wait_js("document.querySelector('#modal[open] #modal-body').textContent.includes('永久替换')")
        self.layout_guide_shot('smartStorage-2', '#modal')
        self.js("document.querySelector('#modal-cancel').click()")
        self.assertEqual(settings.get('media_encoding'), 'original')
        self.js("document.querySelector('#storage-apply').click();document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('#storage-current').textContent.includes('极致节省')")
        self.assertEqual(settings.get('media_encoding'), 'compact')
        self.assertFalse(settings.get('media_lossy_enabled'))
        self.js("""const sel=document.querySelector('#storage-encoding');sel.value='original';sel.dispatchEvent(new Event('change'));
            document.querySelector('#storage-apply').click()""")
        self.wait_js("document.querySelector('#storage-current').textContent.includes('原件保留') && !document.querySelector('#storage-pause').disabled")
        self.js("document.querySelector('#storage-pause').click()")
        self.wait_js("document.querySelector('#storage-pause').textContent==='暂停整理'")
        self.assertFalse(self.js("return !!document.querySelector('#storage-duplicates,[data-action=similar]')"))
        self.pointer_click('#navigation [data-route=tools]')
        self.wait_js("document.querySelector('.tool-card[data-route=duplicates]')")
        self.pointer_click('.tool-card[data-route=duplicates]')
        self.wait_js("document.querySelector('[data-check=pixels]')?.ariaPressed==='true'")
        self.layout_guide_shot('pixelDuplicates-1','.check-options')
        self.pointer_click('.check-start button')
        self.wait_js("document.querySelector('.check-results')?.textContent.includes('灰阶练习')")
        self.wait_js("[...document.querySelectorAll('.check-preview img')].every(img=>img.naturalWidth>0)")
        self.layout_guide_shot('pixelDuplicates-2','.duplicate-tool')
        self.js("document.querySelector('.check-preview[aria-label*=灰阶练习]').click()")
        self.wait_js("document.querySelector('#detail[open] .detail-preview img')?.naturalWidth===540")

    def test_storage_mode_and_maintenance_status(self):
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        status = dict(supported=True, phase='done', checked=12, compressed=3, decompressed=0, failed=1)
        get, post = self.service.get, self.service.post

        def get_with_status(route, query):
            return dict(status) if route == '/api/storage/status' else get(route, query)

        def post_with_retry(route, body):
            if route == '/api/storage/retry':
                status.update(checked=13, failed=0)
                return {}
            return post(route, body)

        with patch.object(self.service, 'get', get_with_status), patch.object(self.service, 'post', post_with_retry):
            self.js("document.querySelector('[data-route=settings]').click();")
            self.wait_js("document.querySelector('#storage-status')?.textContent.includes('失败 1 项')")
            self.assertEqual(self.js("return document.querySelector('#storage-mode').value"), 'balanced')
            self.js("document.querySelector('#storage-retry').click();")
            self.wait_js("document.querySelector('#storage-status').textContent.includes('已检查 13 项')")
            self.js("""const select=document.querySelector('#storage-mode');select.value='space';
                select.dispatchEvent(new Event('change',{bubbles:true}));""")
            self.wait_js("!document.querySelector('#storage-mode').disabled")
            self.assertEqual(settings.load(force=True)['media_storage_mode'], 'space')
            status.update(supported=False, phase='unsupported')
            self.js("document.documentElement.dataset.beforeReload='true';")
            self.page.triggerAction(QWebEnginePage.WebAction.Reload)
            self.wait_js("!document.documentElement?.dataset.beforeReload && document.querySelector('#storage-status')?.textContent.includes('不支持文件压缩')")
            self.assertEqual(self.js("return document.querySelector('#storage-mode').value"), 'space')
            self.assertFalse(self.js("return document.querySelector('#storage-retry').disabled"))

    def test_lossy_storage_requires_confirmation_each_time_it_is_enabled(self):
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        mutations = []
        get, post = self.service.get, self.service.post

        def with_stats(route, query):
            data = get(route, query)
            if route == '/api/storage/status':
                return {**data, 'lossy_enabled': settings.get('media_lossy_enabled'),
                        'lossy_converted': 3, 'lossy_saved_bytes': 1048576, 'lossy_failed': 1}
            return data

        def record_write(route, body):
            if route == '/api/settings':
                mutations.append(dict(body))
            return post(route, body)

        with (patch.object(self.service, 'get', with_stats), patch.object(self.service, 'post', record_write),
              patch.object(self.service.storage, 'request')):
            self.js("document.querySelector('[data-route=settings]').click();")
            self.wait_js("document.querySelector('#storage-lossy-status')?.textContent.includes('已压缩 3 项')")
            self.assertIn('1.0 MB', self.js("return document.querySelector('#storage-lossy-status').textContent;"))
            self.assertFalse(self.js("return document.querySelector('#storage-lossy').checked;"))
            for dismiss in ('cancel', 'escape', 'close'):
                self.js("document.querySelector('#storage-lossy').click();")
                self.wait_js("document.querySelector('#modal').open")
                warning = self.js("return document.querySelector('#modal-body').textContent;")
                for consequence in ('永久丢失', '替换库内原件', '下载和导出', '无法恢复'):
                    self.assertIn(consequence, warning)
                if dismiss == 'escape':
                    QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Escape)
                else:
                    self.js(f"document.querySelector('#modal-{dismiss}').click();")
                self.wait_js("!document.querySelector('#modal').open")
                self.assertFalse(self.js("return document.querySelector('#storage-lossy').checked;"))
            self.assertEqual(mutations, [])
            self.js("document.querySelector('#storage-lossy').click(); document.querySelector('#modal-submit').click();")
            self.wait_js("document.querySelector('#storage-lossy').checked && !document.querySelector('#storage-lossy').disabled")
            self.assertEqual(mutations, [{'media_lossy_enabled': True, 'lossy_confirmed': True,
                                          'expected': {'media_lossy_enabled': False}}])
            self.js("document.documentElement.dataset.beforeReload='true';")
            self.page.triggerAction(QWebEnginePage.WebAction.Reload)
            self.wait_js("!document.documentElement?.dataset.beforeReload && document.querySelector('#storage-lossy')?.checked")
            self.js("document.querySelector('#storage-lossy').click();")
            self.wait_js("!document.querySelector('#storage-lossy').checked && !document.querySelector('#storage-lossy').disabled")
            self.assertEqual(mutations[-1], {'media_lossy_enabled': False, 'expected': {'media_lossy_enabled': True}})
            self.assertFalse(settings.get('media_lossy_enabled'))
            self.js("document.querySelector('#storage-lossy').click();")
            self.wait_js("document.querySelector('#modal').open")
            self.assertEqual(len(mutations), 2)
            self.js("document.querySelector('#modal-cancel').click();")

    def test_compressed_detail_identifies_download_and_original_file_size(self):
        get = self.service.get

        def compressed_info(route, query):
            data = get(route, query)
            return {**data, 'lossy_size': 128, 'lossy_pending': 0} if route == '/api/detail' else data

        with patch.object(self.service, 'get', compressed_info):
            self.js(f"document.querySelector('[data-open=\"{self.single}\"]').click();")
            self.wait_js("document.querySelector('#detail').open")
            self.assertEqual(self.js("return document.querySelector('#detail .detail-actions a').textContent;"), '下载已压缩文件')
            metadata = self.js("return document.querySelector('.detail-meta').textContent;")
            self.assertIn('原始文件大小', metadata)
            self.assertIn('已进行有损压缩', metadata)

    def test_playback_settings_persist_and_control_hover(self):
        import wave
        from src import settings
        self.addCleanup(settings.save, dict(settings.load()))
        source = paths.MEDIA_DIR / 'settings-preview.wav'
        with wave.open(str(source), 'wb') as audio:
            audio.setparams((1, 2, 8000, 0, 'NONE', ''))
            audio.writeframes(bytes(32000))
        song = self.db.insert_media(source.name, paths.to_rel(source), source.name, 'audio', source.stat().st_size)
        self.addCleanup(self.db.delete_media, song)
        Image.new('RGB',(32,32),'blue').save(paths.THUMBS_DIR / f'{song}.jpg')

        def go(route):
            if route == 'browse':
                self.open_roaming_grid()
            else:
                self.pointer_click(f'[data-route={route}]')
            self.wait_js(f"document.body.dataset.page==='{route}' && !document.querySelector('#media-grid[aria-busy]')")
        def change(name, value):
            self.js(f"""const input=document.querySelector('[name="{name}"]');
                if(input.type==='checkbox')input.checked={json.dumps(value)};
                else input.value={json.dumps(value)};
                input.dispatchEvent(new Event('change',{{bubbles:true}}));""")
        def point(mid, event='pointerover'):
            self.js(f"""document.querySelector('.media-card[data-id="{mid}"]').dispatchEvent(
                new PointerEvent('{event}',{{bubbles:true,pointerType:'mouse'}}));""")

        go('settings')
        self.wait_js("document.querySelector('[name=roam_enabled]')")
        self.assertTrue(self.js("return document.querySelector('[name=roam_enabled]').checked"))
        self.assertEqual(self.js("return document.querySelector('[name=roam_interval_s]').value"),'3')
        self.assertEqual(self.js("return document.querySelectorAll('.settings-panel .playback-fields').length"),1)
        self.view.resize(390,800)
        self.wait_js("innerWidth===390")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth && !document.querySelector('.extension-guide').open"))
        self.view.resize(1280,800)
        self.wait_js("innerWidth===1280")
        change('roam_interval_s',1)
        change('roam_group_loop',False)
        change('roam_media_loop',False)
        change('roam_volume',28)
        change('roam_muted',True)
        change('roam_delay_ms',200)
        change('roam_video',False)
        change('roam_enabled',False)
        self.assertTrue(self.js("return document.querySelector('[name=roam_delay_ms]').matches(':disabled')"))
        go('browse')
        point(song)
        QTest.qWait(300)
        self.assertFalse(self.js("return !!document.querySelector('.roam-frame')"))
        self.assertEqual(settings.load(force=True)['roam_volume'],28)
        go('settings')
        self.js("window.beforeReload=true;")
        self.page.triggerAction(QWebEnginePage.WebAction.Reload)
        self.wait_js("!window.beforeReload && document.querySelector('[name=roam_enabled]')")
        self.assertFalse(self.js("return document.querySelector('[name=roam_enabled]').checked"))
        self.assertEqual(self.js("return document.querySelector('output').value;"),'28%')
        change('roam_enabled',True)
        change('roam_groups',False)
        self.assertTrue(self.js("return document.querySelector('[name=roam_interval_s]').disabled"))
        go('browse')
        point(self.gid)
        QTest.qWait(300)
        self.assertFalse(self.js("return !!document.querySelector('.roam-frame')"))
        point(song)
        self.assertFalse(self.js("return !!document.querySelector('.roam-frame audio')"))
        point(song,'pointerout')
        QTest.qWait(300)
        self.assertFalse(self.js("return !!document.querySelector('.roam-frame')"))
        point(song)
        self.wait_js("document.querySelector('.roam-frame audio')?.currentTime>0")
        self.assertEqual(self.js("const p=document.querySelector('.roam-frame audio');return [p.volume,p.muted,p.loop];"),[.28,True,False])
        self.js(f"document.querySelector('[data-open=\"{song}\"]').click()")
        self.wait_js("document.querySelector('#detail[open] audio')")
        self.assertFalse(self.js("return document.querySelector('#detail audio').loop || !!document.querySelector('#detail .playback-loop')"))
        self.js("document.querySelector('[data-action=detail-close]').click()")
        self.wait_js("!document.querySelector('#detail').open")
        go('settings')
        still = paths.MEDIA_DIR / 'settings-still.png'
        Image.new('RGB',(32,32),'green').save(still)
        still_id = self.db.insert_media(still.name, paths.to_rel(still), still.name, 'image', still.stat().st_size)
        self.addCleanup(self.db.delete_media, still_id)
        generate_thumbnail(still,'image',still_id)
        group = self.db.create_group('Playback preferences group',[still_id,song])
        self.addCleanup(self.db.delete_group,group)
        change('roam_audio',False)
        change('roam_groups',True)
        go('browse')
        point(group)
        self.wait_js("document.querySelector('.roam-member')?.textContent.startsWith('1/2')")
        self.wait_js("document.querySelector('.roam-member')?.textContent.startsWith('2/2')",timeout=2)
        self.assertFalse(self.js("return !!document.querySelector('.roam-frame audio')"))
        QTest.qWait(1200)
        self.assertTrue(self.js("return document.querySelector('.roam-member')?.textContent.startsWith('2/2')"))

    def test_library_cards_keep_uniform_size_across_fullscreen_and_pagination(self):
        self.js("""const original=window.fetch;
            window.fetch=(url,...args)=>{
                if(!String(url).startsWith('/api/media?'))return original(url,...args);
                const offset=Number(new URL(url,location.href).searchParams.get('offset'));
                const total=window.fixtureTotal??119;
                const items=Array.from({length:Math.min(60,total-offset)},(_,i)=>({
                    id:1000+offset+i,original_name:'work-'+(offset+i),media_type:'image',missing:true,
                    width:i%2?1199:270,height:i%2?2048:322,
                    search_match:i%13===0?{field:'notes',before:'',match:'example',after:' long note'.repeat(7)}:null,
                    authors:[{name:i%3?'Long publisher name '.repeat(10):'A'}]
                }));
                return Promise.resolve(new Response(JSON.stringify({total,items})));
            };
            window.rowsFit=()=>{
                const grid=document.querySelector('#media-grid'), edge=grid.getBoundingClientRect().right;
                const rows=new Map();
                for(const card of grid.children){
                    const box=card.getBoundingClientRect();
                    if(!rows.has(box.top))rows.set(box.top,[]);
                    rows.get(box.top).push(box);
                }
                const lines=[...rows.values()], first=lines[0];
                const last=lines.at(-1), sample=first[0];
                const uniform=lines.flat().every(box=>
                    Math.abs(box.width-sample.width)<1 && Math.abs(box.height-sample.height)<1);
                const complete=lines.slice(0,-1);
                return uniform && first.length>=2 && last.length<=first.length &&
                    complete.every(row=>row.length===first.length && Math.abs(edge-row.at(-1).right)<1) &&
                    last.every((box,i)=>Math.abs(box.left-first[i].left)<1);
            };
            document.querySelector('#refresh').click();""")
        self.wait_js("document.querySelectorAll('#media-grid .media-card').length===60")

        def check_dimensions():
            self.assertTrue(self.js("""return [...document.querySelectorAll('.card-meta')].every(meta=>{
                const publisher=meta.firstElementChild, measure=meta.lastElementChild;
                const range=document.createRange();range.selectNodeContents(measure);
                const rects=range.getClientRects();
                return rects.length===1 && rects[0].left>=publisher.getBoundingClientRect().right-1 &&
                    rects[0].right<=meta.getBoundingClientRect().right+1;
            })"""))

        def check_grid():
            self.wait_js("window.rowsFit()")
            check_dimensions()

        check_grid()
        for width in (1600, 1920):
            self.view.resize(width, 1080)
            self.wait_js(f"innerWidth==={width}")
            check_grid()
        self.assertTrue(self.js("""const grid=document.querySelector('#media-grid');
            const last=grid.lastElementChild.getBoundingClientRect();
            return grid.getBoundingClientRect().right-last.right>=last.width-1;"""),
            "A wide 60-item page should leave unused columns after its last card")
        self.view.showFullScreen()
        self.assertTrue(self.view.isFullScreen())
        self.wait_js(f"innerWidth==={self.view.screen().geometry().width()}")
        check_grid()
        self.js("document.querySelector('#pagination [aria-label=下一页]').click()")
        self.wait_js("document.querySelectorAll('.media-card').length===59")
        self.assertEqual(self.js("return document.querySelector('.media-card').dataset.id"), '1060')
        check_grid()
        self.view.showNormal()
        self.wait_js("innerWidth===1920")
        self.view.resize(390, 800)
        self.wait_js("innerWidth===390")
        check_grid()
        self.js("document.querySelector('#list-view').click()")
        self.wait_js("document.querySelector('#media-grid.list:not([aria-busy])')")
        check_dimensions()
        self.js("document.querySelector('#grid-view').click()")
        self.wait_js("document.querySelector('#media-grid:not(.list):not([aria-busy])')")
        check_grid()
        self.js("window.fixtureTotal=61;document.querySelector('#refresh').click()")
        self.wait_js("document.querySelectorAll('.media-card').length===1")
        self.assertTrue(self.js("""const grid=document.querySelector('#media-grid');
            const card=grid.firstElementChild.getBoundingClientRect(), box=grid.getBoundingClientRect();
            return Math.abs(card.left-box.left)<1 &&
                Math.abs(card.width*2+parseFloat(getComputedStyle(grid).columnGap)-box.width)<1;"""))

    def test_grid_visible_priority_prefetch_reuse_and_abort(self):
        for i in range(67):
            name = f"grid-speed-{i:03}.jpg"
            mid = self.db.insert_media(name, "media/"+name, name, "image", 128, 100, 80)
            self.addCleanup(self.db.delete_media, mid)
            Image.new("RGB", (100, 80), "#7aa8cc").save(paths.THUMBS_DIR / f"{mid}.jpg")
        self.js("""window.lowImages=[];
            const Original=window.Image;
            window.Image=class extends Original {
                constructor(){super();lowImages.push(this);}
            };
            const run=window.fetch;
            window.fetch=(url,opts)=>{
                if(String(url).startsWith('/api/media?') && opts.priority==='low')
                    window.speculation=opts.signal;
                return run(url,opts);
            };
            location.hash='#library?spec='+encodeURIComponent(JSON.stringify({keyword:'grid-speed'}));""")
        self.wait_js("document.querySelectorAll('.media-card').length===60 && document.querySelector('.media-card img')?.naturalWidth>0")
        self.assertTrue(self.js("return document.querySelector('.media-card img').fetchPriority==='high'"))
        self.js("window.firstGridThumb=document.querySelector('.media-card img');")
        self.wait_js("window.speculation && lowImages.filter(img=>img.naturalWidth>0).length===7", timeout=14)
        self.js("document.querySelector('#pagination [data-page-step=\"1\"]').click();")
        self.wait_js("document.querySelectorAll('.media-card').length===7 && window.speculation.aborted")
        self.assertTrue(self.js("return lowImages.includes(document.querySelector('.media-card img'));"))
        self.js("document.querySelector('#pagination [data-page-step=\"-1\"]').click();")
        self.wait_js("document.querySelectorAll('.media-card').length===60")
        self.assertTrue(self.js("return document.querySelector('.media-card img')===firstGridThumb;"))

    def test_media_pagination_dots_and_arrow_destinations(self):
        self.js("""const q=document.querySelector('#search');q.focus();q.value='abc';q.setSelectionRange(2,2)""")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Left)
        self.wait_js("document.querySelector('#search').selectionStart===1")
        self.js("document.querySelector('#search').value=''")
        self.js("""const fetchPage=window.fetch;
            window.fetch=async (url,...options)=>{
                if(!String(url).startsWith('/api/media?'))return fetchPage(url,...options);
                const data=await (await fetchPage('/api/media?offset=0')).json();
                return new Response(JSON.stringify({total:421,items:data.items}));
            };""")
        self.js("location.hash='#browse';")
        def check(page, labels):
            self.wait_js(f"document.querySelector('.page-count')?.textContent==='{page} / 8'")
            self.assertEqual(self.js("return [...document.querySelectorAll('.page-dot')].map(b=>Number(b.dataset.page)+1);"),labels)
            self.assertEqual(self.js("return Number(document.querySelector('.page-dot[aria-current=page]').dataset.page)+1;"),page)
        def click(label):
            self.js(f"document.querySelector('#pagination [aria-label=\"{label}\"]').click();")
        check(1,[1,2,3,4,5])
        for dark in (False, True):
            self.js(f"document.body.classList.toggle('dark',{json.dumps(dark)});")
            marks = self.js("""return [...document.querySelectorAll('.page-controls button')].map(button=>{
                const shape=button.querySelector('svg').firstElementChild;
                const box=shape.getBoundingClientRect(), style=getComputedStyle(shape);
                return {center:box.y+box.height/2, fill:style.fill, stroke:style.stroke,
                        dot:button.classList.contains('page-dot'),current:button.hasAttribute('aria-current')};
            });""")
            centers = [mark['center'] for mark in marks]
            self.assertLessEqual(max(centers)-min(centers),.5)
            dots = [mark for mark in marks if mark['dot']]
            self.assertTrue(all(dot['stroke']=='none' and dot['fill']!='none' for dot in dots))
            current = next(dot['fill'] for dot in dots if dot['current'])
            self.assertTrue(all(dot['fill']!=current for dot in dots if not dot['current']))
        self.assertTrue(self.js("return document.querySelector('[aria-label=首页]').disabled;"))
        click('第 4 页')
        check(4,[2,3,4,5,6])
        click('下一页')
        check(5,[3,4,5,6,7])
        click('末页')
        check(8,[4,5,6,7,8])
        self.assertTrue(self.js("return document.querySelector('#pagination [aria-label=下一页]').disabled;"))
        click('上一页')
        check(7,[4,5,6,7,8])
        click('首页')
        check(1,[1,2,3,4,5])
        self.js("document.querySelector('#search').focus()")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        check(2,[1,2,3,4,5])

    def test_cover_paging_preserves_selection_and_search_restarts_at_first_page(self):
        self.js(f"document.querySelector('[data-open=\"{self.single}\"]').click();")
        self.wait_js("document.querySelector('#detail').open")
        self.js("document.querySelector('[data-action=cover]').click();")
        self.wait_js("document.querySelectorAll('#cover-candidates [data-cover]').length===60")
        self.js("document.querySelector('#cover-candidates [data-cover]').click();document.querySelector('#cover-pagination [aria-label=末页]').click();")
        self.wait_js("document.querySelector('#cover-pagination .page-count')?.textContent==='2 / 2'")
        self.assertTrue(self.js("return document.querySelector('#cover-pagination [aria-label=下一页]').disabled;"))
        self.js("document.querySelector('#cover-search').focus()")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Left)
        self.wait_js("document.querySelector('#cover-candidates .chosen')")
        self.js("""document.querySelector('#cover-pagination [aria-label=末页]').click();
            const search=document.querySelector('#cover-search');search.value='Search fixture';
            search.dispatchEvent(new InputEvent('input',{bubbles:true}));""")
        self.wait_js("document.querySelector('#cover-pagination .page-count')?.textContent==='1 / 1'")
        self.assertEqual(self.js("return document.querySelectorAll('#cover-candidates [data-cover]').length;"),1)
        self.assertTrue(self.js("return document.querySelector('#modal').open;"))

    def test_settings_cleanup_selected_records(self):
        archived = self.db.insert_media("coast.png", "media/coast.png", "海岸速写.png", "image")
        missing = self.db.insert_media("rain.png", "media/rain.png", "雨中街景.png", "image")
        self.service.post("/api/remove", {"ids": [archived], "trash": False})
        self.js("document.querySelector('[data-route=settings]').click()")
        self.wait_js("document.querySelector('#record-scan-status')?.textContent === '尚未检索'")
        # Other UI tests share legacy fixture paths. Keep their layout while running the real missing-file scan.
        with patch.object(self.db, 'sync_group_folders', return_value={}):
            self.js("document.querySelector('#record-scan').click()")
            self.wait_js("document.querySelector('.cleanup-list')?.textContent.includes('雨中街景.png')")
        self.js("""
            for (const row of document.querySelectorAll('.cleanup-record')) {
                if (['海岸速写.png','雨中街景.png'].includes(row.querySelector('strong').textContent)) row.click();
            }
            document.querySelector('[data-delete-records]').click();
        """)
        self.wait_js("document.querySelector('.cleanup-names')?.children.length === 2")
        self.js("document.querySelector('#modal-cancel').click()")
        self.assertIsNotNone(self.db.get_media(missing))
        self.js("document.querySelector('[data-delete-records]').click(); document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('#record-scan-status')?.textContent.startsWith('已删除 2 条')")
        self.assertIsNone(self.db.get_media(missing))
        self.assertIsNotNone(self.db.get_media(self.single))

    def test_delete_author_in_directory_and_profile(self):
        empty = self.db.get_or_create_author("林间画室")
        linked = self.db.get_or_create_author("海岸画室")
        self.addCleanup(self.db.delete_author, empty)
        self.addCleanup(self.db.delete_author, linked)
        self.db.add_authors_to_medias([self.single], [linked])
        self.js("document.querySelector('[data-route=authors]').click()")
        self.wait_js("document.querySelector('#creator-search')")
        self.js("const q=document.querySelector('#creator-search'); q.value='画室'; q.dispatchEvent(new Event('input'))")
        self.wait_js("document.querySelectorAll('.creator-section').length === 2 && location.hash.includes('keyword')")
        remove = f'[data-creator-delete="{empty}"]'
        self.assertTrue(self.js(f"return document.querySelector('{remove}').previousElementSibling.matches('.creator-identity')"))
        self.assertTrue(self.js(f"""return document.querySelector('[data-creator-profile="{linked}"]').nextElementSibling.textContent.trim()==='1 份作品'"""))
        self.assertEqual(self.js("return document.querySelectorAll('[data-creator-delete]').length"), 1)
        self.js(f"document.querySelector('{remove}').click()")
        self.wait_js("document.querySelector('#modal[open] #modal-body')?.textContent.includes('林间画室')")
        self.js("document.querySelector('#modal-cancel').click()")
        self.assertIsNotNone(self.db.get_author(empty))
        self.js(f"document.querySelector('{remove}').click(); document.querySelector('#modal-submit').click()")
        self.wait_js(f"!document.querySelector('{remove}') && !document.querySelector('#modal').open")
        self.assertIsNone(self.db.get_author(empty))
        self.js(f"""document.querySelector('[data-creator-profile="{linked}"]').click()""")
        self.wait_js("document.querySelector('#creator-search')?.placeholder === '搜索该发布者的作品'")
        self.js("const q=document.querySelector('#creator-search'); q.value='未匹配的作品'; q.dispatchEvent(new Event('input'))")
        self.wait_js("document.querySelector('.creator-empty') && !document.querySelector('.creator-work')")
        self.assertFalse(self.js("return !!document.querySelector('[data-creator-delete]')"))
        self.db.remove_authors_from_medias([self.single], [linked])
        self.js("document.querySelector('#refresh').click()")
        self.wait_js("document.querySelector('[data-creator-delete]')")
        self.js("document.querySelector('[data-creator-delete]').click(); document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('#creator-search')?.value==='画室' && document.querySelectorAll('.creator-section').length===0")
        self.assertIsNone(self.db.get_author(linked))
        self.assertIsNotNone(self.db.get_media(self.single))

    def test_empty_authors_filter_search_back_and_delete_one(self):
        authors = [self.db.get_or_create_author(f"筛选画室 {n}") for n in range(8)]
        for aid in authors:
            self.addCleanup(self.db.delete_author, aid)
        self.db.add_authors_to_medias([self.single], [authors[-1]])
        self.js("document.querySelector('[data-route=authors]').click()")
        self.wait_js("document.querySelector('#creator-empty-only')")
        self.js("document.querySelector('#creator-empty-only').click()")
        self.wait_js("location.hash.includes('empty_only') && document.querySelectorAll('[data-creator-delete]').length===6 && !document.querySelector('.creator-work')")
        self.js("const q=document.querySelector('#creator-search'); q.value='筛选画室'; q.dispatchEvent(new Event('input'))")
        self.wait_js("document.querySelectorAll('.creator-section').length===6 && document.querySelector('.creator-identity').textContent.includes('筛选画室')")
        self.assertTrue(self.js("return document.querySelector('#creator-empty-only').checked"))
        self.js("document.querySelector('[data-creator-action=page][aria-label=下一页]').click()")
        self.wait_js("document.querySelectorAll('.creator-section').length===1")
        self.js("document.querySelector('.creator-identity').click()")
        self.wait_js("document.querySelector('#creator-search') && !document.querySelector('#creator-empty-only')")
        self.js("document.querySelector('[data-creator-action=back]').click()")
        self.wait_js("document.querySelector('#creator-empty-only')?.checked && document.querySelectorAll('.creator-section').length===1")
        self.assertFalse(self.js("return !!document.querySelector('[data-creator-action=delete-page]')"))
        self.js("document.querySelector('[data-creator-delete]').click()")
        self.wait_js("document.querySelector('#modal[open] #modal-body')?.textContent.includes('筛选画室 6')")
        self.js("document.querySelector('#modal-cancel').click()")
        self.assertIsNotNone(self.db.get_author(authors[6]))
        self.js("document.querySelector('[data-creator-delete]').click(); document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('#creator-empty-only')?.checked && document.querySelectorAll('.creator-section').length===6 && !location.hash.includes('page=1')")
        self.assertIsNone(self.db.get_author(authors[6]))
        self.js("document.querySelector('#creator-empty-only').click()")
        self.wait_js("!location.hash.includes('empty_only') && document.querySelector('#creator-search').value==='筛选画室'")
        self.assertIsNotNone(self.db.get_author(authors[7]))

    def test_author_work_rail_and_group_entry(self):
        self.view.resize(900, 800)
        self.js("document.querySelector('[data-route=authors]').click();")
        self.wait_js("document.querySelector('.creator-rail')")
        self.assertEqual(self.js("return document.querySelectorAll('.creator-section').length;"), 2)
        self.assertEqual(self.js("return document.querySelectorAll('.creator-work').length;"), 4)
        self.js("document.querySelector('.creator-rail').focus()")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Right)
        self.wait_js("document.querySelector('.creator-rail').scrollLeft>50")
        self.js(f"document.querySelector('[data-creator-profile=\"{self.author}\"]').click();")
        self.wait_js("document.querySelectorAll('.creator-work').length===5")
        self.assertEqual(self.js("return document.querySelector('.creator-page-count').textContent;"), "1/65")
        badge = "document.querySelector('.creator-page-count')"
        self.js(f"{badge}.scrollIntoView({{block:'center',inline:'center'}});")
        QTest.mouseMove(self.view.focusProxy(),QPoint(5,5))
        self.wait_js(f"getComputedStyle({badge}).opacity==='0'")
        x,y = self.js(f"const r={badge}.closest('button').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];")
        QTest.mouseMove(self.view.focusProxy(),QPoint(round(x),round(y)))
        self.wait_js(f"getComputedStyle({badge}).opacity==='1'")
        self.js(f"document.querySelector('[data-creator-work=\"{self.gid}\"]').click();")
        self.wait_js("document.querySelector('#group-browser').open && document.querySelector('[data-group-action=close]')")
        self.js("document.querySelector('[data-group-action=close]').click();")
        self.wait_js("!document.querySelector('#group-browser').open && document.querySelector('.creator-rail')")

    def test_author_upload_time_order_in_directory_and_detail(self):
        rows = [self.db.get_media(self.gid), *self.db.list_author_works(self.author)]
        self.addCleanup(self.db.save_editor, [dict(id=r["id"], published_at=r["published_at"]) for r in rows])
        extras = [r["id"] for r in rows if r["id"] not in (self.gid, self.single)]
        self.db.save_editor([
            dict(id=self.gid, published_at="2025-03-01T12:00:00Z"),
            dict(id=self.single, published_at="2025-02-01T12:00:00Z"),
            dict(id=extras[0], published_at="2025-01-01T12:00:00Z"),
            *[dict(id=mid, published_at=None) for mid in extras[1:]]])
        expected = [self.gid, self.single, *extras]
        self.js("document.querySelector('[data-route=authors]').click();")
        self.wait_js("document.querySelector('.creator-rail')")
        self.assertEqual(self.js("return [...document.querySelectorAll('.creator-work')].map(n=>Number(n.dataset.workId));"), expected[:4])
        self.js(f"document.querySelector('[data-creator-profile=\"{self.author}\"]').click();")
        self.wait_js("document.querySelectorAll('.creator-work').length===5")
        self.assertEqual(self.js("return [...document.querySelectorAll('.creator-work')].map(n=>Number(n.dataset.workId));"), expected)

    def test_author_favorite_does_not_reset_horizontal_position(self):
        self.view.resize(900, 800)
        self.js("document.querySelector('[data-route=authors]').click();")
        self.wait_js("document.querySelector('.creator-rail')")
        self.js("document.querySelector('.creator-scroll.next:not(:disabled)').click();")
        self.wait_js("document.querySelector('.creator-rail').scrollLeft>50")
        target = self.js("return Number(document.querySelector('.creator-favorite').dataset.creatorFavorite);")
        before = self.db.get_media(target)["favorite"]
        self.js("document.querySelector('.creator-favorite').click();")
        self.wait_js("!document.querySelector('.creator-favorite').disabled")
        self.assertNotEqual(self.db.get_media(target)["favorite"], before)
        self.assertGreater(self.js("return document.querySelector('.creator-rail').scrollLeft;"), 50)

    def test_author_rail_on_narrow_screen_keeps_images_inside_cards(self):
        self.view.resize(390, 844)
        self.js("document.querySelector('[data-route=authors]').click();")
        self.wait_js("document.querySelector('.creator-work-image img')")
        dimensions = self.js("const card=document.querySelector('.creator-work-image').getBoundingClientRect();const img=document.querySelector('.creator-work-image img').getBoundingClientRect();return {overflow:document.documentElement.scrollWidth>window.innerWidth,cardHeight:card.height,imageHeight:img.height,hasNext:!document.querySelector('.creator-scroll.next').disabled};")
        self.assertFalse(dimensions["overflow"])
        self.assertLessEqual(dimensions["imageHeight"], dimensions["cardHeight"] + 1)
        self.assertTrue(dimensions["hasNext"])

    def test_author_arrows_center_in_buttons_and_image_area(self):
        self.view.resize(900, 800)
        self.js("document.querySelector('[data-route=authors]').click();")
        self.wait_js("document.querySelector('.creator-scroll.next:not(:disabled) svg')")
        for width, height in ((900, 800), (390, 844)):
            self.view.resize(width, height)
            QTest.qWait(60)
            self.js("document.querySelector('.creator-scroll.next:not(:disabled)').click();")
            self.wait_js("document.querySelector('.creator-rail').scrollLeft>50")
            geometry = self.js("const viewport=document.querySelector('.creator-viewport');const image=viewport.querySelector('.creator-work-image').getBoundingClientRect();return [...viewport.querySelectorAll('.creator-scroll')].map(button=>{const b=button.getBoundingClientRect(),s=button.querySelector('svg').getBoundingClientRect();return {x:Math.abs((s.left+s.right-b.left-b.right)/2),y:Math.abs((s.top+s.bottom-b.top-b.bottom)/2),imageCenter:Math.abs((b.top+b.bottom-image.top-image.bottom)/2)};});")
            for arrow in geometry:
                self.assertLessEqual(arrow["x"], 1)
                self.assertLessEqual(arrow["y"], 1)
                self.assertLessEqual(arrow["imageCenter"], 1)

    def test_author_directory_fits_two_complete_work_rows_in_viewport(self):
        other=self.db.find_author('Empty creator')['id']
        mids=[mid for mid in self.db.list_media_ids_for_author(self.author) if mid!=self.gid]
        self.db.add_authors_to_medias(mids,[other])
        self.addCleanup(self.db.remove_authors_from_medias,mids,[other])
        self.js("document.querySelector('[data-route=authors]').click();")
        self.wait_js("document.querySelectorAll('.creator-rail').length===2")
        self.wait_js("[...document.querySelectorAll('.creator-work-image img')].every(img=>img.naturalWidth>0)")
        for width,height in ((1280,800),(1366,720),(1920,1080),(1024,768),(390,844)):
            with self.subTest(width=width,height=height):
                self.view.resize(width,height)
                QTest.qWait(120)
                self.js("window.scrollTo(0,0);")
                geometry=self.js("return {height:innerHeight,overflow:document.documentElement.scrollWidth>innerWidth,rows:[...document.querySelectorAll('.creator-section')].slice(0,2).map(n=>{const r=n.getBoundingClientRect(),image=n.querySelector('.creator-work-image').getBoundingClientRect(),caption=n.querySelector('.creator-work-caption').getBoundingClientRect();return {top:r.top,bottom:r.bottom,image:image.height,captionBottom:caption.bottom};})};")
                self.assertFalse(geometry['overflow'],geometry)
                self.assertEqual(len(geometry['rows']),2)
                first,second=geometry['rows']
                if width>740:
                    self.assertAlmostEqual(first['top'],second['top'],delta=1)
                else:
                    self.assertGreater(second['top'],first['bottom'])
                if width==1280:self.layout_guide_shot('authors-1')
                for row in geometry['rows']:
                    self.assertGreaterEqual(row['top'],0,geometry)
                    self.assertLessEqual(row['bottom'],geometry['height'],geometry)
                    self.assertLessEqual(row['captionBottom'],geometry['height'],geometry)
                    self.assertGreaterEqual(row['image'],120)
                output=os.environ.get('MFM_TEST_PREVIEW_DIR')
                if output and width in (1280,390):
                    from pathlib import Path
                    Path(output).mkdir(parents=True,exist_ok=True)
                    self.view.grab().save(str(Path(output)/f'authors-compact-{width}.png'))
        directory_height=geometry['rows'][0]['image']
        self.js(f"document.querySelector('[data-creator-profile=\"{self.author}\"]').click();")
        self.wait_js("document.querySelectorAll('.creator-work').length===5")
        self.assertGreater(self.js("return document.querySelector('.creator-work-image').getBoundingClientRect().height;"),directory_height)

    def test_author_back_restores_directory_search_page_and_scroll(self):
        self.view.resize(900,800)
        mids=[mid for mid in self.db.list_media_ids_for_author(self.author) if mid!=self.gid]
        authors=[]
        for index in range(13):
            aid=self.db.get_or_create_author(f'Return creator {index:02}')
            authors.append(aid);self.addCleanup(self.db.delete_author,aid)
            self.db.add_authors_to_medias(mids,[aid])
        from urllib.parse import urlencode
        origin='#authors?'+urlencode(dict(spec=json.dumps(dict(keyword='Return creator')),page=1,sort='size'))
        self.js(f"location.hash={json.dumps(origin)};")
        self.wait_js("document.querySelectorAll('.creator-rail').length===6")
        target=authors[7]
        self.js(f"window.scrollTo(0,200);const rail=document.querySelector('[data-creator-rail=\"{target}\"]');rail.scrollLeft=rail.children[1].offsetLeft-rail.children[0].offsetLeft;")
        QTest.qWait(80)
        before=self.js(f"return [location.hash,scrollY,document.querySelector('[data-creator-rail=\"{target}\"]').scrollLeft];")
        self.assertGreater(before[1],0);self.assertGreater(before[2],50)
        self.js(f"document.querySelector('[data-creator-profile=\"{target}\"]').click();")
        self.wait_js("document.querySelectorAll('.creator-section').length===1 && document.querySelector('#creator-search').placeholder==='搜索该发布者的作品'")
        # Searching within the author must not replace the page that opened it.
        self.js("const input=document.querySelector('#creator-search');input.value='fixture';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.wait_js("document.querySelectorAll('.creator-work').length===1")
        self.js("document.querySelector('[data-creator-action=back]').click();")
        self.wait_js("document.querySelectorAll('.creator-rail').length===6 && document.querySelector('#creator-search').value==='Return creator'")
        self.wait_js(f"Math.abs(scrollY-{before[1]})<=1")
        self.assertEqual(self.js(f"return [location.hash,scrollY,document.querySelector('[data-creator-rail=\"{target}\"]').scrollLeft];"),before)

    def test_author_back_restores_source_media_page_and_selection(self):
        from urllib.parse import urlencode
        source='#browse?'+urlencode(dict(spec=json.dumps(dict(keyword='fixture')),sort='name'))
        self.js(f"location.hash={json.dumps(source)};")
        self.wait_js("document.body.classList.contains('browsing') && document.querySelectorAll('.media-card').length===1")
        self.js(f"document.querySelector('[data-select=\"{self.single}\"]').click();document.querySelector('[data-open=\"{self.single}\"]').click();")
        self.wait_js("document.querySelector('#detail').open")
        origin=self.js("return location.hash;")
        self.js(f"document.querySelector('#detail [data-author=\"{self.author}\"]').click();")
        self.wait_js("document.querySelector('[data-creator-action=back]') && document.body.dataset.page==='authors'")
        self.js("document.querySelector('[data-creator-action=back]').click();")
        self.wait_js("document.body.dataset.page==='browse' && document.querySelector('#detail').open")
        self.assertEqual(self.js("return location.hash;"),origin)
        self.assertEqual(self.js("return [document.querySelector('#search').value,document.querySelector('#sort').value];"),['fixture','name'])
        self.assertTrue(self.js(f"return document.querySelector('[data-select=\"{self.single}\"]').checked;"))

    def test_author_directory_back_returns_to_previous_workspace_page(self):
        self.js("document.querySelector('[data-route=settings]').click();")
        self.wait_js("document.body.dataset.page==='settings'")
        origin=self.js("return location.hash;")
        self.js("document.querySelector('[data-route=authors]').click();")
        self.wait_js("document.querySelector('[data-creator-action=back]')")
        self.js(f"document.querySelector('[data-creator-profile=\"{self.author}\"]').click();")
        self.wait_js("document.querySelectorAll('.creator-section').length===1")
        self.js("history.back();")
        self.wait_js("location.hash==='#authors' && document.querySelectorAll('.creator-section').length===2")
        self.js("document.querySelector('[data-creator-action=back]').click();")
        self.wait_js("document.body.dataset.page==='settings'")
        self.assertEqual(self.js("return location.hash;"),origin)

    def test_direct_author_link_back_stays_in_library(self):
        from urllib.parse import urlencode
        direct=self.url+'#authors?'+urlencode(dict(spec=json.dumps(dict(author_id=self.author))))
        self.page.setUrl(QUrl(direct))
        self.wait_js("document.querySelectorAll('.creator-section').length===1 && document.querySelector('[data-creator-action=back]')")
        self.js("document.querySelector('[data-creator-action=back]').click();")
        self.wait_js("location.hash==='#authors' && document.querySelectorAll('.creator-section').length===2")
        self.js("document.querySelector('[data-creator-action=back]').click();")
        self.wait_js("location.hash==='#library' && document.querySelectorAll('.media-card').length===5")

    def test_themed_select_keyboard(self):
        self.js("document.querySelector('#theme-toggle').click();")
        self.wait_js("document.body.classList.contains('dark')")
        self.js("document.querySelector('.view-options [role=combobox]').click();")
        self.wait_js("document.querySelector('.select-popup [role=option]')")
        self.js("const input=document.querySelector('.view-options [role=combobox]');input.dispatchEvent(new KeyboardEvent('keydown',{key:'End',bubbles:true}));input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));")
        self.wait_js("document.querySelector('#sort').value==='size' && location.hash.includes('sort=size')")
        self.assertEqual(self.js("return document.querySelectorAll('.select-popup').length;"), 0)

    def test_tag_management_hundreds_and_new_category(self):
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelectorAll('.data-table tbody tr').length===60")
        self.assertTrue(self.js("""
            return ['merge','aliases','move'].every(action=>{
              const button=document.querySelector('[data-tag-action='+action+']');
              const tip=button.parentElement.querySelector('.help-tip');
              const rect=tip.getBoundingClientRect();
              return rect.left>button.getBoundingClientRect().right &&
                document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2)===tip;
            });
        """))
        first_tag = self.js("return document.querySelector('[data-select-tag]').dataset.selectTag;")
        self.js("document.querySelector('[data-select-tag]').click();document.querySelector('.table-pagination [aria-label=末页]').click();")
        self.wait_js("document.querySelector('.table-pagination [aria-label=下一页]').disabled")
        self.assertNotEqual(self.js("return document.querySelector('[data-select-tag]').dataset.selectTag;"),first_tag)
        self.js("document.querySelector('.table-pagination [aria-label=首页]').click();")
        self.assertTrue(self.js("return document.querySelector('[data-select-tag]').checked;"))
        self.js("document.querySelector('[data-tag-action=new-tag]').click();")
        self.wait_js("document.querySelector('#manage-category')")
        self.js("document.querySelector('#manage-name').value='Created from UI';const input=document.querySelector('#manage-category');input.focus();input.value='Created category';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.wait_js("document.querySelector('.category-popup').textContent.includes('新建分类')")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open && document.querySelector('#category-tree').textContent.includes('Created category')")
        row = next(r for r in self.db.web_taxonomy()[0] if r["name"] == "Created from UI")
        self.assertEqual(row["category_name"], "Created category")

    def test_group_info_shows_real_disk_directory(self):
        from pathlib import Path
        folder_name = '周末散步'
        self.addCleanup(self.db.rename_group, self.gid, self.db.get_media(self.gid)['original_name'])
        self.db.rename_group(self.gid, folder_name)
        self.js(f"document.querySelector('.media-card[data-id=\"{self.gid}\"] .card-preview').click()")
        self.wait_js("document.querySelector('#group-browser').open && document.querySelector('.vertical-pages')")
        self.js("document.querySelector('[data-group-action=info]').click()")
        self.wait_js("document.querySelector('#detail').open && document.querySelector('#detail-content').textContent.includes('data/media/组/周末散步')")
        folder = paths.MEDIA_DIR / '组' / folder_name
        self.assertTrue((folder / 'page-0.png').is_file())
        with patch('src.web.server.open_folder') as open_folder:
            self.js("document.querySelector('#detail [data-action=reveal-file]').click()")
            deadline = time.monotonic() + 5
            while not open_folder.called and time.monotonic() < deadline:
                QTest.qWait(50)
            open_folder.assert_called_once_with(folder.resolve())
        self.assertTrue(self.js("return document.querySelector('#detail').open"))
        self.capture_editor_guide('reveal-group', 'MFM_REVEAL_GUIDE_DIR')
        if output := os.environ.get('MFM_GROUP_GUIDE_DIR'):
            import subprocess
            import tempfile
            from PySide6.QtWidgets import QFileDialog, QTreeView
            from PySide6.QtCore import QRect
            from PySide6.QtGui import QFont, QFontDatabase
            with tempfile.TemporaryDirectory() as profile:
                subprocess.run([test_support.node_executable(), str(Path(__file__).with_name('group_guide_capture.mjs')),
                                os.environ['MFM_GUIDE_BROWSER'], profile, self.url, str(self.gid),
                                str(Path(output) / 'groupFolders-1.webp')], check=True, timeout=40)
            dialog = QFileDialog(None, '媒体文件夹', str(paths.MEDIA_DIR))
            font_path = Path(os.environ.get('WINDIR', '')) / 'Fonts' / 'msyh.ttc'
            if font_path.is_file():
                font_id = QFontDatabase.addApplicationFont(str(font_path))
                families = QFontDatabase.applicationFontFamilies(font_id)
                if families:
                    dialog.setFont(QFont(families[0], 11))
            dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
            dialog.setViewMode(QFileDialog.ViewMode.Detail)
            dialog.setSidebarUrls([QUrl.fromLocalFile(str(paths.MEDIA_DIR))])
            dialog.resize(940, 620)
            dialog.show()
            try:
                tree = dialog.findChild(QTreeView, 'treeView')
                model = tree.model()
                container = model.index(str(folder.parent))
                tree.setRootIsDecorated(True)
                tree.expand(container)
                for attempt in range(50):
                    index = model.index(str(folder))
                    if index.isValid() and container == index.parent():
                        break
                    QTest.qWait(40)
                self.assertTrue(index.isValid())
                tree.expand(index)
                tree.setCurrentIndex(index)
                QTest.qWait(350)
                tree.scrollTo(container, QTreeView.ScrollHint.PositionAtTop)
                tree.setColumnWidth(0, 330)
                QTest.qWait(100)
                self.assertGreater(model.rowCount(index), 0)
                self.assertTrue(tree.grab(QRect(0,0,tree.width(),min(340,tree.height()))).save(str(Path(output) / 'groupFolders-2.webp'), 'WEBP', 92))
            finally:
                dialog.close()

    def test_group_reading_odd_last_page_and_return(self):
        self.js(f"document.querySelector('.media-card[data-id=\"{self.gid}\"] .card-preview').click();")
        self.wait_js("document.querySelector('.vertical-pages')")
        self.js("document.querySelector('[data-group-mode=list]').click();")
        self.wait_js("document.querySelector('#group-browser').open && document.querySelectorAll('.group-table tbody tr').length===60")
        self.js("document.querySelector('.reader-pagination [aria-label=末页]').click();")
        self.wait_js("document.querySelectorAll('.group-table tbody tr').length===5")
        self.assertEqual(self.js("return document.querySelector('.group-table tbody td').textContent;"),'61')
        self.js("document.querySelector('.reader-pagination [aria-label=首页]').click();")
        self.wait_js("document.querySelectorAll('.group-table tbody tr').length===60")
        self.js("document.querySelector('[data-group-mode=double]').click();")
        self.wait_js("document.querySelectorAll('.reader-page').length===2")
        self.assertEqual(self.js("return document.querySelector('#reader-zoom').value"), "100%")
        self.layout_guide_shot('spread-1','#group-browser .group-modes')
        self.wheel(QPoint(640,400), 120, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.js("return document.querySelector('#reader-zoom').value"), "110%")
        self.js("document.querySelector('[data-group-action=zoom-reset]').click()")
        self.js("document.querySelector('#reader-page').value=2;document.querySelector('[data-group-action=jump]').click();")
        self.wait_js("document.querySelector('.reader-pagination').textContent.includes('2–3 / 65')")
        self.js("document.querySelector('[data-group-action=zoom-out]').click();")
        self.wait_js("[...document.querySelectorAll('.double-pages img')].every(img=>img.naturalWidth>0)")
        edges=self.js("return [...document.querySelectorAll('.double-pages img')].map(img=>{const r=img.getBoundingClientRect();return [r.left,r.right]});")
        self.assertAlmostEqual(edges[0][1],edges[1][0],delta=1)
        for action,spread in [('prev','1–1'),('next','2–3'),('next','4–5'),('prev','2–3')]:
            self.js(f"document.querySelector('[data-group-action={action}]').click();")
            self.wait_js(f"document.querySelector('.reader-pagination').textContent.includes('{spread} / 65')")
        self.js("document.querySelector('#reader-page').value=65;document.querySelector('[data-group-action=jump]').click();")
        self.wait_js("document.querySelectorAll('.reader-page').length===1 && document.querySelector('.reader-page').textContent.includes('65')")
        self.assertTrue(self.js("const spread=document.querySelector('.double-pages').getBoundingClientRect();return document.querySelector('.reader-page').getBoundingClientRect().right<=spread.x+spread.width/2+1"))
        self.js("document.querySelector('[data-group-member]').click();")
        self.wait_js("document.querySelector('#detail').open")
        self.js("document.querySelector('[data-action=detail-close]').click();")
        self.wait_js("!document.querySelector('#detail').open && document.querySelector('#group-browser').open")
        self.assertEqual(self.js("return document.querySelectorAll('.reader-page').length;"), 1)
        self.js("document.querySelector('[data-group-mode=vertical]').click();")
        self.wait_js("document.querySelector('.vertical-pages')")
        self.assertLessEqual(self.js("return document.querySelectorAll('.reader-page').length;"), 12)
        self.wheel(QPoint(640,400), -120, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.js("return document.querySelector('#reader-zoom').value"), "70%")
        self.js("document.querySelector('[data-group-mode=double]').click()")
        self.wait_js("document.querySelector('#reader-zoom').value==='90%'")

    def test_fresh_group_open_resets_reader_and_unreadable_groups_use_list(self):
        self.js(f"location.hash='#library?item={self.gid}';")
        self.wait_js("document.querySelector('.vertical-pages') && document.querySelector('#reader-zoom').value==='80%'")
        self.js("document.querySelector('[data-group-action=zoom-in]').click();document.querySelector('[data-group-mode=list]').click();")
        self.wait_js("document.querySelector('.group-table')")
        self.js("document.querySelector('[data-group-action=close]').click();")
        self.wait_js("!document.querySelector('#group-browser').open")
        self.js(f"location.hash='#library?item={self.gid}';")
        self.wait_js("document.querySelector('#group-browser').open && document.querySelector('.vertical-pages') && document.querySelector('#reader-zoom').value==='80%'")
        audio = self.db.insert_media("sound.wav","media/sound.wav","sound.wav","audio",10)
        self.addCleanup(self.db.delete_media,audio)
        for members in ([], [audio]):
            gid = self.db.create_group('List fixture',members)
            self.addCleanup(self.db.delete_group,gid)
            self.js(f"location.hash='#library?item={gid}';")
            self.wait_js(f"document.querySelector('.group-table') && document.querySelector('[data-group-mode=vertical]').disabled && document.querySelectorAll('.group-table [data-group-member]').length==={len(members)}")
            self.assertTrue(self.js("return document.querySelector('[data-group-mode=list]').classList.contains('primary');"))

    def test_shared_reading_exact_page_new_device(self):
        self.addCleanup(self.db.save_position,{"clear":True})
        self.js(f"location.hash='#library?item={self.gid}'")
        self.wait_js("document.querySelector('.vertical-pages')")
        self.js("document.querySelector('[data-group-mode=double]').click()")
        self.wait_js("document.querySelector('.double-pages')")
        self.js("document.querySelector('#reader-page').value=23;document.querySelector('[data-group-action=jump]').click()")
        self.wait_js("document.querySelector('figcaption')?.textContent.includes('第 23 页')")
        self.js("document.querySelector('[data-group-action=checkpoint]').click()")
        self.wait_js("document.querySelector('#toast').textContent.includes('接续')")
        self.assertEqual(self.db.reading_position()["member"],self.members[22])
        QTest.qWait(700)
        self.layout_guide_shot('sharedReading-1','#group-browser header.group-toolbar')
        with self.second_page(shared=False) as other:
            other.profile.setHttpUserAgent(other.profile.httpUserAgent()+' MediaFilesManagerAndroid/1')
            other.view.resize(393,830)
            other.page.setUrl(QUrl(self.url+'?phone=1#roam'))
            other.wait_js("document.querySelector('[data-continue]')?.textContent.includes('第 23 页')")
            QTest.qWait(450)
            other.layout_guide_shot('sharedReading-2','[data-shared-reading]')
            other.js("document.querySelector('[data-continue]').click()")
            other.wait_js(f"document.querySelector('.double-pages [data-group-member]')?.dataset.groupMember==='{self.members[22]}'")
            self.assertTrue(other.js("return document.documentElement.scrollWidth<=innerWidth"))

    def test_video_marks_seek_star_and_edit(self):
        import subprocess
        ffmpeg=paths.find_tool('ffmpeg')
        if not ffmpeg:self.skipTest('Video fixture needs ffmpeg')
        png=paths.DATA_DIR/'marks-source.png'
        harbour_scene(1).save(png)
        clip=paths.MEDIA_DIR/'远航.webm'
        subprocess.run([ffmpeg,'-y','-v','error','-loop','1','-framerate','4','-i',str(png),
                        '-t','9','-c:v','libvpx-vp9','-threads','1','-pix_fmt','yuv420p',str(clip)],check=True,timeout=25)
        mid=self.db.insert_media(clip.name,paths.to_rel(clip),clip.name,'video',clip.stat().st_size,720,440,duration=9)
        self.addCleanup(self.db.delete_media,mid)
        self.addCleanup(self.db.save_position,{"clear":True})
        self.js(f"location.hash='#library?item={mid}'")
        self.wait_js("document.querySelector('#detail video')?.readyState>=1&&document.querySelector('[data-mark-add]')")
        self.js("const v=document.querySelector('#detail video');v.pause();v.currentTime=4.25;document.querySelector('[data-mark-add]').click()")
        self.wait_js("document.querySelector('#mark-time')?.valueAsNumber===4.25")
        self.js("""document.querySelector('#mark-label').value='帆船、日落';document.querySelector('#mark-notes').value='画面右侧的小船';
          document.querySelector('#mark-star').click()""")
        self.wait_js("!document.querySelector('#detail video').seeking")
        self.js("document.querySelector('#mark-label').focus();document.querySelector('#mark-label').blur()")
        def repaint_paused_video():
            if os.environ.get("MFM_LAYOUT_GUIDE_DIR"):
                self.js("for(const a of document.getAnimations())if(Number.isFinite(a.effect.getTiming().iterations))a.finish()")
                for w in (1281,1280,1282,1280,1281,1280):
                    self.view.resize(w,800)
                    QTest.qWait(220)
                    self.view.grab()
        repaint_paused_video()
        self.layout_guide_shot('videoMarks-1','#modal')
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('[data-seek]')?.textContent.includes('★')")
        self.js("document.querySelector('[data-mark-stars]').click();document.querySelector('[data-video-marks]').scrollIntoView({block:'center',behavior:'instant'})")
        repaint_paused_video()
        self.layout_guide_shot('videoMarks-2','[data-video-marks]')
        self.js("document.querySelector('#detail video').currentTime=0;document.querySelector('[data-seek]').click()")
        self.wait_js("Math.abs(document.querySelector('#detail video').currentTime-4.25)<.05")
        self.js("document.querySelector('[data-action=save-reading]').click()")
        self.wait_js("document.querySelector('#toast').textContent.includes('接续')")
        self.assertAlmostEqual(self.db.reading_position()["seconds"],4.25,places=1)
        self.js("document.querySelector('[data-mark-edit]').click();document.querySelector('#mark-notes').value='近景';document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('.video-marks').textContent.includes('近景')")
        self.js("document.querySelector('[data-mark-remove]').click();document.querySelector('#modal-submit').click()")
        self.wait_js("!document.querySelector('[data-seek]')")
        self.assertEqual(self.db.video_marks(mid),[])

    def test_group_reading_arrow_keys(self):
        self.pointer_click(f'.media-card[data-id="{self.gid}"] .card-preview')
        self.wait_js("document.querySelector('.vertical-pages')")
        self.assertEqual(self.js("return [...document.querySelectorAll('[data-group-mode]')].map(n=>n.textContent);"), ['下拉阅读','双页阅读','成员列表'])
        self.assertEqual(self.js("return document.querySelector('#reader-zoom').value;"), '80%')
        self.assertEqual(self.js("return document.querySelector('.reader-pages').style.width;"), '80%')
        self.wait_js("document.querySelector('.vertical-pages img')?.naturalWidth>0")
        pane = "document.querySelector('.reading-content')"
        def press(key):
            QTest.keyClick(self.view.focusProxy(), key)

        def expect_pages(pages):
            self.wait_js(f"document.querySelector('.reader-pagination').textContent.includes('{pages} / 65')")

        press(Qt.Key.Key_Down)
        self.wait_js(f"{pane}.scrollTop>0")
        self.assertEqual(self.js(f"return [document.activeElement==={pane},getComputedStyle({pane}).outlineStyle];"), [True, 'none'])
        press(Qt.Key.Key_Up)
        self.wait_js(f"{pane}.scrollTop===0")
        press(Qt.Key.Key_Right)
        expect_pages('13–24')
        press(Qt.Key.Key_Left)
        expect_pages('1–12')

        self.pointer_click('[data-group-mode=double]')
        expect_pages('1–2')
        self.assertEqual(self.js(f"return [document.activeElement==={pane},getComputedStyle({pane}).outlineStyle];"), [True, 'none'])
        self.js("const input=document.querySelector('#reader-page');input.focus();input.value=1;")
        press(Qt.Key.Key_Up)
        self.wait_js("document.querySelector('#reader-page').value==='2'")
        expect_pages('1–2')
        press(Qt.Key.Key_Return)
        expect_pages('2–3')
        for key, pages in [(Qt.Key.Key_Up, '1–1'), (Qt.Key.Key_Left, '1–1'),
                           (Qt.Key.Key_Down, '2–3'), (Qt.Key.Key_Right, '4–5')]:
            press(key)
            expect_pages(pages)
        self.js("const input=document.querySelector('#reader-page');input.focus();input.value=65;")
        press(Qt.Key.Key_Return)
        expect_pages('65–65')
        press(Qt.Key.Key_Right)
        press(Qt.Key.Key_Left)
        expect_pages('63–64')
        self.pointer_click('[data-group-mode=list]')
        page = "document.querySelector('#group-browser .page-count')?.textContent"
        self.wait_js(f"{page}==='2 / 2'")
        self.pointer_click('#reader-page')
        press(Qt.Key.Key_Left)
        self.wait_js(f"{page}==='1 / 2'")
        self.js("document.querySelector('[data-group-member]').click()")
        self.wait_js("document.querySelector('#detail').open")
        self.js("""const field=document.querySelector('#detail-notes');field.focus();field.value='Draft';
            field.dispatchEvent(new Event('input',{bubbles:true}));""")
        press(Qt.Key.Key_Right)
        self.answer_dialog(False)
        self.assertEqual(self.js("return document.querySelector('#detail-notes').value"), 'Draft')
        press(Qt.Key.Key_Right)
        self.answer_dialog()
        self.wait_js(f"document.querySelector('#detail .detail-actions [data-favorite=\"{self.members[1]}\"]')")
        self.assertEqual(self.js(f"return {page}"), '1 / 2')

    def test_category_lookup_selects_existing_without_creating_prefix(self):
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('[data-tag-action=new-tag]')")
        self.js("document.querySelector('[data-tag-action=new-tag]').click();")
        self.wait_js("document.querySelector('#manage-category')")
        self.js("document.querySelector('#manage-name').value='Lookup tag';const input=document.querySelector('#manage-category');input.focus();input.value='Many';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.assertEqual(self.js("""
            const option = document.querySelector('.category-popup .focused');
            const style = getComputedStyle(option);
            return [option.textContent, style.boxShadow, style.textDecorationLine];
        """), ['Many tags', 'none', 'underline'])
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Return)
        # Qt delivers native keys asynchronously to the Chromium renderer.
        self.wait_js("document.querySelector('#manage-category').getAttribute('aria-expanded')==='false'")
        self.assertEqual(self.js("return document.querySelector('#manage-category').value;"), "Many tags")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        saved = next(r for r in self.db.web_taxonomy()[0] if r["name"] == "Lookup tag")
        self.addCleanup(self.db.delete_tag, saved["id"])
        self.assertEqual(saved["category_id"], self.category)
        self.assertNotIn("Many", [r["name"] for r in self.db.list_categories()])

    def open_editor(self):
        self.js(f'const checkbox=document.querySelector(`[data-select="{self.single}"]`);if(!checkbox.checked)checkbox.click();document.querySelector(`#batch-edit`).click();')
        self.wait_js("document.querySelectorAll('#editor-tags [data-pick-tag]').length===60")

    def stage_import_choice(self, captured, *, existing_first=False, source_tags=()):
        import io
        author='Capture choice creator' if captured else 'Local choice creator'
        if captured:
            payload=dict(source_url='https://www.pixiv.net/artworks/989',title='Choice media',description='Choice caption',
                         published_at='2026-11-12T12:34:56Z',page_count=2,illust_type=0,tags=list(source_tags),author=dict(id='997',name=author),
                         assets=[dict(url=f'https://i.pximg.net/img-original/989_p{i}.png',kind='image',width=48,height=64) for i in range(2)])
            uid=self.service.capture_prepare(payload)['upload_id']
        else:uid=self.service.upload_start()['upload_id']
        for index in range(2):
            out=io.BytesIO();Image.new('RGB',(48,64),(20+index*80,210 if captured else 110,45)).save(out,'PNG');raw=out.getvalue()
            if captured:self.service.capture_upload(uid,index,io.BytesIO(raw),len(raw))
            else:self.service.upload_file(uid,f'[作者={author}]/image-{index}.png',io.BytesIO(raw),len(raw))
        if captured:
            self.service.capture_finish(uid)
            self.service.post('/api/capture/ack',dict(upload_id=uid))
        existing_id = None
        if existing_first:
            source = self.service.uploads[uid]['files'][0]
            result = import_files(self.db, [source], recognize_folders=False)
            self.assertFalse(result['failed'], result)
            existing_id, = result['imported']
            self.db.set_alias(existing_id, 'Previously curated')
            self.addCleanup(self.db.delete_media, existing_id)
        def cleanup():
            profile=self.db.find_author(author)
            if profile:
                mids=self.db.list_media_ids_for_author(profile['id'])
                for mid in mids:
                    row=self.db.get_media(mid)
                    if row and row['media_type']=='group':self.db.delete_group(mid)
                for mid in mids:
                    if self.db.get_media(mid):self.db.delete_media(mid)
                self.db.delete_author(profile['id'])
            if uid in self.service.uploads:self.service.release_upload(uid)
        self.addCleanup(cleanup)
        self.js(f"location.hash='#edit?upload={uid}';")
        self.wait_js("document.querySelector('#editor-group-mode + .select-control') && document.querySelectorAll('.editor-item').length===2")
        return author, existing_id

    def test_import_heading_help_stays_attached_without_triggering_actions(self):
        self.stage_import_choice(captured=False)
        for width in (1280, 390):
            self.view.resize(width, 800)
            self.wait_js(f"innerWidth==={width}")
            for action, topic in (('suspend', 'suspendImport'), ('handoff', 'phoneHandoff')):
                with self.subTest(width=width, action=action):
                    selector = f'.editor-heading [data-editor={action}] + .help-anchor .help-tip'
                    self.assertTrue(self.js(f"""
                        const help=document.querySelector('{selector}');
                        const a=help.parentElement.previousElementSibling.getBoundingClientRect();
                        const b=help.getBoundingClientRect();
                        return a.left>=0 && b.right<=innerWidth && a.right===b.left &&
                            a.top===b.top && a.bottom===b.bottom && b.width>=24;
                    """))
                    self.pointer_click(selector)
                    self.wait_js(f"document.querySelector('.help-guide-link')?.hash==='#{topic}'")
                    self.assertTrue(self.js("return location.hash.startsWith('#edit') && !document.querySelector('#modal').open"))
                    QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Escape)
                    self.wait_js("!document.querySelector('.help-tooltip')")

    def stage_phone_transfer(self, index, *, restored=False):
        import io
        from src.mobile import PhoneHandler
        from src.web.import_drafts import load_upload
        # Use the actual transfer handler and isolated desktop server, without a physical phone.
        handler=PhoneHandler.__new__(PhoneHandler)
        handler.server=self.server
        uid=self.service.upload_start()["upload_id"]
        self.addCleanup(self.service.release_upload,uid)
        data=io.BytesIO()
        Image.new("RGB",(32,40),(index*25,145,80)).save(data,"PNG")
        with self.service.lock:
            self.service.uploads[uid]["phone_owner"]="test-phone"
        self.service.upload_file(uid,"phone.png",io.BytesIO(data.getvalue()),data.tell())
        body=dict(upload_id=uid,client_id=f"{index:032x}",count=1,
                  draft=dict(items=[dict(file="phone.png",alias=f"手机草稿{index}",tags=[])],position=0))
        with self.service.lock:
            self.assertTrue(handler.transfer("/api/phone/transfer","test-phone",body)["pending"])
            if restored:
                self.service.uploads[uid]=load_upload(self.service.uploads[uid]["root"].parent)
        return uid

    def test_phone_batches_open_append_suspend_and_handoff(self):
        first=self.stage_phone_transfer(1)
        second=self.stage_phone_transfer(2)
        self.wait_js("document.querySelector('#capture-banner').textContent.includes('2 批')")
        self.assertTrue(self.js("return document.body.dataset.page==='library'"))
        self.pointer_click('[data-action=capture-open]')
        self.wait_js("document.querySelector('[data-field=alias]')?.value==='手机草稿1'")
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===2")
        self.js("""const input=document.querySelector('[data-field=alias]');
            input.value='电脑上的修改';input.dispatchEvent(new Event('input',{bubbles:true}))""")
        third=self.stage_phone_transfer(3)
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===3")
        self.assertEqual(self.js("return document.querySelector('[data-field=alias]').value"),"电脑上的修改")
        self.js(f"""document.querySelector('[data-batch-id="{second}"]').click()""")
        self.wait_js("document.querySelector('[data-field=alias]')?.value==='手机草稿2'")
        self.pointer_click('[data-editor=suspend]')
        self.wait_js("document.querySelector('#import-link:not([hidden])')?.textContent.includes('3 批')")
        fourth=self.stage_phone_transfer(4)
        self.wait_js("document.querySelector('#import-link:not([hidden])')?.textContent.includes('4 批')")
        self.pointer_click('#import-link')
        self.wait_js("document.querySelector('[data-field=alias]')?.value==='手机草稿2'")
        self.assertEqual(self.js("return [...document.querySelectorAll('[data-batch-id]')].map(b=>b.dataset.batchId)"),
                         [first,second,third,fourth])
        self.js("document.querySelector('[data-editor=handoff]').click()")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('[data-field=alias]')?.value==='电脑上的修改'")
        fifth=self.stage_phone_transfer(5)
        self.wait_js(f"""document.querySelector('[data-batch-id="{fifth}"]')""")
        self.assertEqual(self.js("return [...document.querySelectorAll('[data-batch-id]')].map(b=>b.dataset.batchId)"),
                         [first,third,fourth,fifth])
        self.assertNotIn('editor_page',self.service.uploads[second])
        self.js(f"""document.querySelector('[data-batch-id="{fourth}"]').click()""")
        self.wait_js("document.querySelector('[data-field=alias]')?.value==='手机草稿4'")

    def test_phone_batches_restore_together(self):
        ids=[self.stage_phone_transfer(i,restored=True) for i in (1,2)]
        self.wait_js("document.querySelector('#import-link:not([hidden])')?.textContent.includes('2 批')")
        self.assertTrue(all('editor_page' not in self.service.uploads[uid] for uid in ids))
        self.pointer_click('#import-link')
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===2")
        self.pointer_click('[data-editor=suspend]')
        self.wait_js("document.querySelector('#import-link:not([hidden])')?.textContent.includes('2 批')")

    def test_pc_handoff_flushes_and_releases_for_phone(self):
        self.stage_import_choice(captured=False)
        uid = self.js("return new URLSearchParams(location.hash.split('?')[1]).get('upload')")
        self.js("""
            const n = document.querySelector('[data-field=alias]');
            n.value='春日山景';n.dispatchEvent(new Event('input',{bubbles:true}));
            document.querySelector('[data-editor=handoff]').click();
        """)
        self.wait_js("document.querySelector('#modal').open && document.querySelector('#modal-submit').textContent==='交给手机'")
        self.layout_guide_shot('phoneHandoff-3','#modal')
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("document.body.dataset.page==='library' && document.querySelector('[data-action=capture-open]')")
        upload = self.service.uploads[uid]
        self.assertEqual(upload["draft"]["items"][0]["alias"],"春日山景")
        self.assertTrue(upload["pending_capture"])
        self.assertNotIn("editor_page",upload)
        self.js("document.querySelector('[data-action=capture-open]').click()")
        self.wait_js("document.querySelector('[data-field=alias]')?.value==='春日山景'")

    def test_restart_import_link_counts_unclaimed_batches_and_follows_other_page(self):
        import io
        from src.web.import_drafts import load_upload, save_members
        ids = []
        for index in range(7):
            uid = self.service.upload_start()["upload_id"]
            ids.append(uid)
            self.addCleanup(self.service.release_upload, uid)
            image = io.BytesIO()
            Image.new("RGB", (32, 32), (index * 20, 100, 200)).save(image, "PNG")
            self.service.upload_file(uid, f"样图-{index}.png", io.BytesIO(image.getvalue()), image.tell())
            with self.service.lock:
                upload = self.service.uploads[uid]
                save_members(upload)
                self.service.uploads[uid] = load_upload(upload["root"].parent)
        link = "document.querySelector('#import-link:not([hidden])')?.textContent==='待处理导入 · 7 批'"
        with self.second_page(shared=False) as other:
            for page in (self, other):
                page.wait_js(link)
                self.assertTrue(page.js("return document.querySelector('#capture-banner').hidden && document.body.dataset.page==='library'"))
            self.assertTrue(all(not self.service.uploads[uid].get("editor_page") for uid in ids))
            if directory := os.environ.get('MFM_RESTART_IMPORT_GUIDE_DIR'):
                QTest.qWait(300)
                shot = self.view.grab().copy(self.view.width()-580, 0, 580, 106)
                self.assertTrue(shot.save(os.path.join(directory, 'suspendImport-3.webp'), 'WEBP', 95))
            self.pointer_click('#import-link')
            self.wait_js("document.querySelectorAll('[data-batch-id]').length===7")
            other.wait_js("document.querySelector('#import-link').hidden && document.querySelector('#capture-banner').hidden")
            self.pointer_click('[data-editor=suspend]')
            self.wait_js(link)
            self.assertTrue(self.js("return document.querySelector('#capture-banner').hidden"))

    def test_restart_import_link_recovers_editor_and_pending_ai(self):
        from src.web.import_drafts import load_upload
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        store.change(dict(name="导入示例", format="responses", base="http://localhost:11434/v1", model="vision"))
        self.stage_import_choice(captured=False)
        uid = self.js("return location.hash.split('upload=')[1].split('&')[0]")
        self.js("""
            const mode=document.querySelector('#editor-group-mode');
            mode.value='group';mode.dispatchEvent(new Event('change',{bubbles:true}));
            document.querySelector('#editor-group-name').value='山间日记';
            document.querySelector('[data-editor=item][data-index="1"]').click();
            const notes=document.querySelector('[data-field=notes]');
            notes.value='云层下的山峰';notes.dispatchEvent(new Event('input',{bubbles:true}));
            document.querySelector('#editor-new-tag').value='山景';
            document.querySelector('[data-editor=new-tag]').click();
            document.querySelector('#editor-ai-tool > summary').click();
        """)
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        self.js("""
            const original=window.fetch;
            window.fetch=async (url,...args)=>url==='/api/ai/tag'
                ?new Response(JSON.stringify({suggestions:[{action:'add',name:'绿色',category:'颜色'}]}))
                :original(url,...args);
            document.querySelector('[data-ai-op=run]').click();
        """)
        self.wait_js("document.querySelector('.ai-proposal')?.textContent.includes('绿色')")
        self.pointer_click('[data-editor=suspend]')
        self.wait_js("document.body.dataset.page==='library'")
        self.tearDown()
        with self.service.lock:
            folder = self.service.uploads[uid]["root"].parent
            self.service.uploads[uid] = load_upload(folder)
        self.setUp()
        self.wait_js("document.querySelector('#import-link:not([hidden])')?.textContent==='待处理导入 · 1 批'")
        self.assertTrue(self.js("return document.querySelector('#capture-banner').hidden"))
        self.pointer_click('#import-link')
        self.wait_js("document.querySelector('[data-field=notes]')?.value==='云层下的山峰'")
        self.assertEqual(self.js("return document.querySelector('#editor-group-name').value"), '山间日记')
        self.assertEqual(self.js("return document.querySelector('#editor-group-mode').value"), 'group')
        self.assertTrue(self.js("return document.querySelector('#editor-page').textContent.includes('山景')"))
        self.js("document.querySelector('#editor-ai-tool > summary').click()")
        self.wait_js("document.querySelector('.ai-proposal')?.textContent.includes('绿色')")
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.answer_dialog()
        self.wait_js("document.body.dataset.page==='library'")
        self.assertTrue(self.js("return document.querySelector('#import-link').hidden && document.querySelector('#capture-banner').hidden"))
        self.assertNotIn(uid, self.service.uploads)
        self.assertFalse(folder.exists())

    def test_suspended_import_keeps_member_and_notifies_when_ai_finishes(self):
        self.assertFalse(self.js("return !!document.querySelector('#library-roam')"))
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="导入示例",format="responses",base="http://localhost:11434/v1",model="vision"))
        self.stage_import_choice(captured=False)
        self.js("document.querySelector('[data-editor=item][data-index=\"1\"]').click();"
                "const n=document.querySelector('[data-field=notes]');n.value='第二件的备注';n.dispatchEvent(new Event('input',{bubbles:true}));"
                "document.querySelector('#editor-ai-tool > summary').click()")
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        self.js("""const original=window.fetch;
            window.fetch=async (url,...args)=>{
                if(url!=='/api/ai/tag')return original(url,...args);
                await new Promise(resolve=>window.finishImportAI=resolve);
                return new Response(JSON.stringify({suggestions:[{action:'add',name:'绿色',category:'颜色'}]}));
            };document.querySelector('[data-ai-op=run]').click()""")
        self.wait_js("window.finishImportAI")
        def screenshot(step,height):
            if directory:=os.environ.get('MFM_SUSPEND_IMPORT_GUIDE_DIR'):
                QTest.qWait(180)
                shot=self.view.grab().copy(0,0,self.view.width(),height)
                self.assertTrue(shot.save(os.path.join(directory,f'suspendImport-{step}.webp'),'WEBP',95))
        self.js("window.scrollTo(0,0)")
        screenshot(1,360)
        self.pointer_click('[data-editor=suspend]')
        self.wait_js("document.body.dataset.page==='library' && document.querySelector('#import-link[aria-busy=true]')?.offsetWidth")
        self.assertEqual(self.js("return getComputedStyle(document.querySelector('#import-link'),'::before').animationName"),'import-spin')
        screenshot(2,305)
        self.open_editor()
        self.js("document.querySelector('#import-link').click()")
        self.assertIn('ids=',self.js("return location.hash"))
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.wait_js("document.body.dataset.page==='library'")
        self.pointer_click('[data-route=tasks]')
        self.wait_js("document.body.dataset.page==='tasks'")
        self.js("finishImportAI()")
        self.wait_js("document.querySelector('#import-link[aria-busy=false]')?.textContent.includes('打标已结束') && document.querySelector('#toast').textContent.includes('完成 1 件')")
        self.pointer_click('#import-link')
        self.wait_js("document.querySelector('.ai-proposal')?.textContent.includes('绿色')")
        self.assertEqual(self.js("return document.querySelector('[data-field=notes]').value"),'第二件的备注')
        self.js("history.back()")
        self.wait_js("document.body.dataset.page==='tasks' && !document.querySelector('#import-link').hidden")
        self.js("history.forward()")
        self.wait_js("document.querySelector('[data-field=notes]')?.value==='第二件的备注'")
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.answer_dialog()
        self.wait_js("document.body.dataset.page==='tasks' && document.querySelector('#import-link').hidden")

    def test_suspended_batches_accept_new_capture_and_report_ai_failure(self):
        from test_capture import CaptureTests
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="批次示例",format="responses",base="http://localhost:11434/v1",model="vision"))
        self.stage_import_choice(captured=False)
        def add_capture(title):
            payload=CaptureTests.payload(self,count=1)
            payload['title']=title
            uid=CaptureTests.upload(self,payload)
            self.addCleanup(self.service.release_upload,uid)
            self.service.capture_finish(uid)
            return uid
        second=add_capture("第二批")
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===2")
        self.js(f"document.querySelector('[data-batch-id=\"{second}\"]').click()")
        self.wait_js(f"location.hash.includes('{second}') && document.querySelector('[data-ai-op=run]')?.disabled===false")
        self.js("""document.querySelector('[data-import-choose]').click();
            document.querySelectorAll('[data-import-check]')[1].click();
            const original=window.fetch;
            window.fetch=async (url,...args)=>{
                if(url!=='/api/ai/tag/stream')return original(url,...args);
                await new Promise(resolve=>window.finishBatchAI=resolve);
                return new Response(JSON.stringify({error:'测试连接已断开'}),{status:502});
            };document.querySelector('[data-import-run]').click()""")
        self.wait_js("window.finishBatchAI")
        self.pointer_click('[data-editor=suspend]')
        self.wait_js("document.body.dataset.page==='library' && document.querySelector('#import-link[aria-busy=true]')?.offsetWidth")
        add_capture("暂离后到达")
        self.wait_js("document.body.dataset.page==='library' && document.querySelector('#import-link').textContent.includes('3 批')")
        self.js("finishBatchAI()")
        self.wait_js("document.querySelector('#toast.error')?.textContent.includes('测试连接已断开') && document.querySelector('#import-link[aria-busy=false]')?.textContent.includes('打标出错')")
        self.assertIn('按批次打标',self.js("return document.querySelector('#toast').textContent"))
        self.pointer_click('#import-link')
        self.wait_js(f"location.hash.includes('{second}') && document.querySelectorAll('[data-batch-id]').length===3")
        self.assertIn('测试连接已断开',self.js("return document.querySelector('.import-batch-list').textContent"))
        # The third batch has not been opened yet. A failed first load still allows leaving and retrying.
        self.js("""const previous=window.fetch;
            window.fetch=(url,...args)=>{
                if(url!=='/api/editor/upload')return previous(url,...args);
                window.fetch=previous;
                return Promise.resolve(new Response(JSON.stringify({error:'预览暂时不可用'}),{status:503}));
            }""")
        for remaining in (2,1):
            self.js("document.querySelector('[data-editor=cancel]').click()")
            self.answer_dialog()
            self.wait_js(f"document.querySelectorAll('[data-batch-id]').length==={remaining}")
        self.wait_js("document.querySelector('#editor-page [role=alert]')?.textContent.includes('预览暂时不可用')")
        self.pointer_click('[data-suspend]')
        self.wait_js("document.body.dataset.page==='library' && !document.querySelector('#import-link').hidden")
        self.pointer_click('#import-link')
        self.wait_js("document.querySelector('[data-field=alias]')?.value==='暂离后到达'")

    def test_local_import_appends_and_saves_one_batch_at_a_time(self):
        import base64
        import io
        def choose_file(name, color):
            image=io.BytesIO()
            Image.new('RGB',(5,7),color).save(image,'PNG')
            content=base64.b64encode(image.getvalue()).decode()
            self.js(f"const bytes=Uint8Array.from(atob('{content}'),c=>c.charCodeAt(0));"
                    f"const files=new DataTransfer();files.items.add(new File([bytes],'{name}',{{type:'image/png'}}));"
                    "const picker=document.querySelector('#file-picker');picker.files=files.files;picker.dispatchEvent(new Event('change'));")
        choose_file('first-batch.png', '#ac3484')
        self.wait_js("document.querySelector('[data-field=original_name]')?.value==='first-batch.png'")
        self.assertFalse(self.js("return !!document.querySelector('.import-batches')"))
        first=self.js("return new URLSearchParams(location.hash.split('?')[1]).get('upload')")
        self.addCleanup(self.service.release_upload, first)
        self.js("const n=document.querySelector('#editor-subdir');n.value='示例';n.dispatchEvent(new Event('input',{bubbles:true}))")
        choose_file('second-batch.png', '#7c3454')
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===2")
        for width in (1450,1000,390,1280):
            self.view.resize(width,800)
            self.wait_js(f"innerWidth==={width}")
            widths=self.js("return [...document.querySelectorAll('.media-editor-layout > .editor-sidebar')].map(n=>n.getBoundingClientRect().width)")
            self.assertEqual(len(widths),2)
            self.assertAlmostEqual(widths[0],widths[1],delta=1)
        self.assertEqual(self.js("return document.querySelector('#editor-subdir').value"), '示例')
        self.js("document.querySelectorAll('[data-batch-id]')[1].click()")
        self.wait_js("document.querySelector('[data-field=original_name]')?.value==='second-batch.png'")
        self.assertEqual(self.js("return document.querySelector('#editor-subdir').value"), '')
        second=self.js("return document.querySelector('[aria-pressed=true][data-batch-id]').dataset.batchId")
        self.addCleanup(self.service.release_upload, second)
        digest=next(iter(self.service.uploads[second]['digests'].values()))
        def cleanup_media():
            if row:=self.db.get_media_by_sha256(digest):
                self.db.delete_media(row['id'])
        self.addCleanup(cleanup_media)
        self.js("document.querySelector('#editor-save').click()")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===1 && document.querySelector('#editor-subdir').value==='示例'")
        self.assertNotIn(second,self.service.uploads)
        self.assertIn(first,self.service.uploads)
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.answer_dialog()
        self.wait_js("document.body.dataset.page==='library'")
        self.assertNotIn(first,self.service.uploads)
        self.assertEqual(self.db.get_media_by_sha256(digest)['original_name'],'second-batch.png')

    def test_import_tag_conflicts_reuse_matching_edits_and_choose_differences(self):
        import base64
        import io
        from hashlib import sha256
        labels = ['海岸风景', '沿岸灯塔']
        ids = [self.db.get_or_create_tag(name) for name in labels]
        for tid in ids:
            self.addCleanup(self.db.delete_tag, tid)
        for name in ('地点示例', '风景示例'):
            cid = self.db.get_or_create_category(name)
            self.addCleanup(self.db.delete_category, cid)
        self.js("window.beforeTagFixtureReload=true")
        self.page.setUrl(QUrl(self.url))
        self.wait_js("!window.beforeTagFixtureReload && document.querySelectorAll('.media-card').length===5")
        digests = []
        for i in range(3):
            out = io.BytesIO()
            Image.new('RGB', (27, 19), (23, 81+i, 220)).save(out, 'PNG')
            digests.append(sha256(out.getvalue()).hexdigest())
            data = base64.b64encode(out.getvalue()).decode()
            self.js(f"""const dt=new DataTransfer();dt.items.add(new File([Uint8Array.from(atob('{data}'),c=>c.charCodeAt(0))],'海边-{i+1}.png',{{type:'image/png'}}));
                document.dispatchEvent(new DragEvent('drop',{{dataTransfer:dt,bubbles:true}}))""")
            if i:
                self.wait_js(f"document.querySelectorAll('[data-batch-id]').length==={i+1}")
                self.js(f"document.querySelectorAll('[data-batch-id]')[{i}].click()")
            self.wait_js(f"document.querySelector('[data-field=original_name]')?.value==='海边-{i+1}.png'")
            uid = self.js("return new URLSearchParams(location.hash.split('?')[1]).get('upload')")
            self.addCleanup(self.service.release_upload, uid)
            for tid, name in zip(ids, labels):
                self.editor_tag_search(name)
                chip = f'#editor-tags [data-pick-tag="t{tid}"]'
                self.assertTrue(self.js(f'return !!document.querySelector({json.dumps(chip)})'))
                self.js(f'document.querySelector({json.dumps(chip)}).click()')
                target = '地点示例' if i < 2 else '风景示例'
                self.assertTrue(self.drag_editor_tag(chip, f'[data-drop-category="{target}"]'))
        def cleanup():
            for digest in digests:
                if row := self.db.get_media_by_sha256(digest):
                    self.db.delete_media(row['id'])
        self.addCleanup(cleanup)
        self.js("document.querySelector('[data-import-save-all]').click();document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('#import-tag-conflicts[open]')?.textContent.includes('第 3 次导入')")
        self.assertTrue(all(self.db.get_media_by_sha256(d) for d in digests[:2]))
        self.assertIsNone(self.db.get_media_by_sha256(digests[2]))
        for name in [*labels, '第 1 次导入已保存', '地点示例', '风景示例', '未分类']:
            self.assertIn(name, self.js("return document.querySelector('#import-tag-conflicts').textContent"))
        self.js("document.querySelector('#import-tag-conflicts .modal-actions button[type=button]').click()")
        self.wait_js("!document.querySelector('#modal').open && document.querySelectorAll('[data-batch-id]').length===1")
        self.assertIsNone(self.db.get_media_by_sha256(digests[2]))
        self.js("document.querySelector('#editor-save').click();document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelectorAll('#import-tag-conflicts fieldset').length===2")
        self.js("""for(const f of document.querySelectorAll('#import-tag-conflicts fieldset')){
            const value=f.querySelector('legend').textContent.includes('灯塔')?'1':'0';
            f.querySelector('input[value="'+value+'"]').click();
        }""")
        self.capture_editor_guide('import-conflicts', 'MFM_CONFLICT_GUIDE_DIR')
        self.js("document.querySelector('#import-tag-conflicts button[type=submit]').click()")
        self.wait_js("document.body.dataset.page==='library'")
        self.assertEqual([self.db.tag_editor_state(t)['category_name'] for t in ids], ['地点示例', '风景示例'])
        last = self.db.get_media_by_sha256(digests[2])
        self.assertEqual({t['id'] for t in self.db.get_tags_for_media(last['id'])}, set(ids))

    def test_import_reviews_colliding_name_and_new_alias_owner_before_copy(self):
        main, first, second = [self.db.get_or_create_tag(name) for name in ('岸边', '月光', '潮汐')]
        for tid in (main, first, second):
            self.addCleanup(self.db.delete_tag, tid)
        self.js("document.querySelector('#refresh').click()")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{main}\"]')")
        self.stage_import_choice(captured=False)
        uid = self.js("return new URLSearchParams(location.hash.split('?')[1]).get('upload')")
        digests = list(self.service.uploads[uid]['digests'].values())
        self.editor_tag_search('岸边')
        self.js("document.querySelector('[data-editor=tag-aliases]').click();document.querySelector('#editor-tag-aliases').value='海潮';document.querySelector('#modal-submit').click()")
        self.wait_js("!document.querySelector('#modal').open")
        self.js("document.querySelector('[data-editor=tag-rename]').click();document.querySelector('#editor-rename-tag').value='月色';document.querySelector('#modal-submit').click()")
        self.wait_js("!document.querySelector('#modal').open")
        self.db.save_web_tag('月光', first, aliases=['月色'])
        self.db.save_web_tag('潮汐', second, aliases=['海潮'])
        self.js("document.querySelector('#editor-save').click();document.querySelector('#modal-submit').click()")
        dialog = '#import-tag-conflicts'
        self.wait_js(f"document.querySelector('{dialog}')?.textContent.includes('月光')")
        self.assertFalse(any(self.db.get_media_by_sha256(d) for d in digests))
        self.js(f"""const d=document.querySelector('{dialog}');d.querySelector('input[value="1"]').click();
            d.querySelector('input[type=text]').value='海岸线';d.querySelector('button[type=submit]').click()""")
        self.wait_js(f"document.querySelector('{dialog}')?.textContent.includes('潮汐')")
        self.assertIsNotNone(self.db.get_tag(second))
        self.assertFalse(any(self.db.get_media_by_sha256(d) for d in digests))
        self.js(f"""const d=document.querySelector('{dialog}');d.querySelector('input[value="1"]').click();d.querySelector('button[type=submit]').click()""")
        self.wait_js("document.body.dataset.page==='library'")
        self.assertIsNotNone(self.db.get_tag(first))
        self.assertIsNone(self.db.get_tag(second))
        state = self.db.tag_editor_state(main)
        self.assertEqual(state['name'], '海岸线')
        self.assertTrue({'海潮', '潮汐'}.issubset(state['aliases']))

    def test_import_reviews_aliases_when_another_batch_created_the_draft_tag(self):
        self.stage_import_choice(captured=False)
        self.js("document.querySelector('#editor-new-tag').value='晨雾';document.querySelector('[data-editor=new-tag]').click()")
        self.editor_tag_search('晨雾')
        self.js("document.querySelector('[data-editor=tag-aliases]').click();document.querySelector('#editor-tag-aliases').value='朝雾';document.querySelector('#modal-submit').click()")
        self.wait_js("!document.querySelector('#modal').open")
        tid = self.db.save_web_tag('晨雾', aliases=['薄雾'])
        self.addCleanup(self.db.delete_tag,tid)
        self.js("document.querySelector('#editor-save').click();document.querySelector('#modal-submit').click()")
        self.wait_js("document.querySelector('#import-tag-conflicts')?.textContent.includes('薄雾')")
        self.assertIn('朝雾',self.js("return document.querySelector('#import-tag-conflicts').textContent"))
        self.assertEqual(self.db.tag_editor_state(tid)['aliases'],['薄雾'])
        self.js("""const d=document.querySelector('#import-tag-conflicts');d.querySelector('input[value="1"]').click();d.querySelector('button[type=submit]').click()""")
        self.wait_js("document.body.dataset.page==='library'")
        self.assertEqual(self.db.tag_editor_state(tid)['aliases'],['朝雾'])

    def test_switching_import_batches_keeps_list_scroll(self):
        import base64
        import io
        image = io.BytesIO()
        Image.new('RGB', (8, 4), '#5a4381').save(image, 'PNG')
        content = base64.b64encode(image.getvalue()).decode()
        self.js(f"""const pixels=Uint8Array.from(atob('{content}'),c=>c.charCodeAt(0));
            for(let i=0;i<18;i++){{
                const transfer=new DataTransfer();
                transfer.items.add(new File([pixels],'scroll-batch-'+i+'.png',{{type:'image/png'}}));
                document.dispatchEvent(new DragEvent('drop',{{dataTransfer:transfer,bubbles:true}}));
            }}""")
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===18", timeout=20)
        ids = self.js("return [...document.querySelectorAll('[data-batch-id]')].map(n=>n.dataset.batchId)")
        for uid in ids:
            self.addCleanup(self.service.release_upload, uid)

        for width, scroller, indices in (
            (1280, '.import-batches .editor-items', (14, 13, 14)),
            (600, '.import-batches .import-batch-list', (16, 15, 16)),
        ):
            with self.subTest(width=width):
                self.view.resize(width, 800)
                self.wait_js(f"innerWidth==={width}")
                pane = f"document.querySelector('{scroller}')"
                for index in indices:
                    selector = f'[data-batch-id="{ids[index]}"]'
                    before = self.js(f"""const pane={pane};
                        const target=document.querySelector({json.dumps(selector)}).getBoundingClientRect();
                        pane.scrollTop+=target.top-pane.getBoundingClientRect().top-(pane.clientHeight-target.height)/2;
                        return pane.scrollTop;""")
                    self.assertGreater(before, 0)
                    self.pointer_click(selector)
                    self.wait_js(f"document.querySelector({json.dumps(selector)})?.getAttribute('aria-pressed')==='true' && "
                                 f"document.querySelector('[data-field=original_name]')?.value==='scroll-batch-{index}.png'")
                    self.assertEqual(self.js(f"return {pane}.scrollTop;"), before, f"batch {index+1}")
                self.js("""document.querySelector('[data-import-choose]').click();
                    const list=document.querySelector('.import-batch-options');
                    list.scrollTop=list.scrollHeight""")
                self.pointer_click('.import-batch-options [data-import-check]:last-child')
                self.wait_js("document.activeElement.matches('[data-import-check]:last-child[aria-pressed=true]')")
                scroll,top,bottom=self.js("""const list=document.querySelector('.import-batch-options');
                    const panel=list.parentElement.getBoundingClientRect();
                    return [list.scrollTop,document.querySelector('[data-import-choose]').getBoundingClientRect().top-panel.top,
                        panel.bottom-document.querySelector('[data-import-run]').getBoundingClientRect().bottom]""")
                self.assertGreater(scroll,0)
                self.assertGreaterEqual(top,-1)
                self.assertGreaterEqual(bottom,-1)
                self.js("document.querySelector('[data-import-choose]').click()")
                self.assertEqual(self.js(f"return {pane}.scrollTop"),before)

    def test_batch_modifier_progress_and_bulk_import_actions(self):
        import base64
        import io
        from pathlib import Path
        from hashlib import sha256
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name='打标示例',format='responses',base='http://localhost:11434/v1',model='vision'))
        self.view.resize(1450,860)
        def stage(index,count):
            files=[]
            for j in range(count):
                out=io.BytesIO()
                Image.new('RGB',(64,48),(20+index*20,100+j*80,120)).save(out,'PNG')
                raw=out.getvalue()
                def cleanup(digest=sha256(raw).hexdigest()):
                    if row:=self.db.get_media_by_sha256(digest):self.db.delete_media(row['id'])
                self.addCleanup(cleanup)
                files.append([f'色彩练习-{index+1}-{j+1}.png',base64.b64encode(raw).decode()])
            self.js(f"const data=new DataTransfer();for(const [name,pixels] of {json.dumps(files)})data.items.add(new File([Uint8Array.from(atob(pixels),c=>c.charCodeAt(0))],name,{{type:'image/png'}}));document.dispatchEvent(new DragEvent('drop',{{dataTransfer:data,bubbles:true}}))")
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        def shot(step):
            if directory:=os.environ.get('MFM_IMPORT_GUIDE_DIR'):
                QTest.qWait(350)
                self.assertTrue(self.view.grab().save(str(Path(directory)/f'importBatches-{step}.webp'),'WEBP',95))
        receipts = {}
        for index,count in enumerate((2,1,1,1)):
            stamp = f"2024-08-0{index+1}T09:45:00.000"
            with patch("src.web.import_drafts.receipt_time", return_value=stamp):
                stage(index,count)
                self.wait_js("document.querySelector('#editor-save')" if not index else f"document.querySelectorAll('[data-batch-id]').length==={index+1}")
            for j in range(count):
                receipts[f"色彩练习-{index+1}-{j+1}.png"] = stamp
        ids=self.js("return [...document.querySelectorAll('[data-batch-id]')].map(n=>n.dataset.batchId)")
        for uid in ids:self.addCleanup(self.service.release_upload,uid)
        self.assertEqual(self.js("return [...document.querySelectorAll('.editor-heading button')].filter(n=>!n.closest('.help-tip')).map(n=>n.textContent)"),
                         ['暂时离开','交给手机','取消导入','取消全部批次导入','确认导入','确认所有批次导入'])
        self.assertTrue(self.js("""
            const boxes=[...document.querySelectorAll('.editor-heading .button')]
                .map(n=>(n.closest('.feature-help') || n).getBoundingClientRect());
            const gap=boxes[1].left-boxes[0].right;
            return boxes.length===6 && gap>0 && boxes.every((box,i)=>box.top===boxes[0].top &&
                box.height===boxes[0].height && (!i || box.left-boxes[i-1].right===gap));
        """))
        self.view.resize(390, 800)
        self.wait_js("innerWidth===390")
        self.assertTrue(self.js("""
            const [cancel,cancelAll,save,saveAll]=[...document.querySelectorAll('.editor-heading .button')]
                .slice(2).map(n=>n.getBoundingClientRect());
            return cancel.top===cancelAll.top && save.top===saveAll.top && save.top>cancel.bottom &&
                cancel.left===save.left && cancelAll.right===saveAll.right && saveAll.right<=innerWidth;
        """))
        self.view.resize(1450, 860)
        self.wait_js("innerWidth===1450")
        self.assertFalse(self.js("return !!document.querySelector('[data-import-check]')"))
        click('[data-import-choose]')
        self.js("""const buttons=()=>[...document.querySelectorAll('[data-import-check]')];
            window.pick=(i,mod={})=>buttons()[i].dispatchEvent(new MouseEvent('click',{bubbles:true,...mod}));
            window.picked=()=>buttons().map(n=>n.getAttribute('aria-pressed')==='true');
            pick(0);pick(2,{shiftKey:true});pick(1,{ctrlKey:true})""")
        self.assertEqual(self.js("return picked()"),[True,False,True,False])
        self.assertEqual(self.js("return document.querySelector('[data-import-choose]').textContent"),'退出选择')
        self.pointer_click('[data-import-choose]')
        self.wait_js("!document.querySelector('[data-import-check]') && document.querySelector('[data-import-all]')")
        self.assertEqual(self.js("return document.querySelector('[data-batch-id].active').dataset.batchId"),ids[0])
        click('[data-import-choose]')
        self.js("document.querySelector('[data-import-check]').focus()")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Escape)
        self.wait_js("document.activeElement.matches('[data-import-choose][aria-expanded=false]')")
        self.assertFalse(self.js("return !!document.querySelector('[data-import-run]')"))
        click('[data-import-choose]')
        self.assertEqual(self.js("return picked()"),[True,False,True,False])
        shot(1)
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        self.js(r"""const original=window.fetch;window.calls=[];
            window.fetch=async(url,options)=>{
                if(url!=='/api/ai/tag/stream')return original(url,options);
                const batches=JSON.parse(options.body).batches;
                calls.push(batches.map(b=>[b.upload_id,b.items.length]));
                return new Response(new ReadableStream({start(controller){
                    let index=0;
                    const send=(kind,value)=>controller.enqueue(new TextEncoder().encode(JSON.stringify({kind,value})+'\n'));
                    options.signal.onabort=()=>controller.error(new DOMException('stop','AbortError'));
                    window.releaseAI=()=>{
                        send('item',{index:index++,requests:0,suggestions:[{action:'add',name:'Tag 009',category:'Many tags',reason:'示例建议'}]});
                        if(index===batches.flatMap(b=>b.items).length){
                            send('result',{requests:1,usage:{input:1280,cached:640,output:256}});
                            controller.close();
                        }
                    };
                }}));
            }""")
        click('[data-import-run]')
        self.wait_js("window.releaseAI && document.querySelector('.batch-progress').textContent.includes('1 / 2')")
        self.assertEqual(self.js("return [...document.querySelectorAll('.batch-progress')].map(n=>n.textContent)"),
                         ['正在打标 · 1 / 2','','等待打标',''])
        shot(2)
        self.assertEqual(self.js("return calls"),[[[ids[0],2],[ids[2],1]]])
        self.js("releaseAI()")
        self.wait_js("document.querySelector('.batch-progress').textContent.includes('2 / 2') && !document.querySelector('[data-proposal]').disabled")
        self.js("releaseAI()")
        self.wait_js("document.querySelectorAll('.batch-progress')[2].textContent.includes('正在打标')")
        self.js("document.querySelector('#editor-ai-tool').open=true")
        click('[data-proposal]')
        self.assertTrue(self.js("return !document.querySelector('[data-ai-op=edit]').disabled"))
        self.layout_guide_shot('importStream-1','.media-editor-layout')
        click('[data-ai-op=edit]')
        self.wait_js("document.querySelector('#modal').open && document.querySelector('.ai-edit-suggestion')")
        click('#modal-cancel')
        self.wait_js("!document.querySelector('#modal').open")
        self.js("releaseAI()")
        self.wait_js("!document.querySelector('[data-import-stop]')")
        self.assertEqual(self.js("return calls.length"),1)
        self.assertEqual(self.js("return [...document.querySelectorAll('.batch-progress')].map(n=>n.textContent)"),
                         ['完成 2 件。 待审核 2 条','','完成 1 件。 待审核 1 条',''])
        self.assertTrue(self.js("""const text=document.querySelector('.import-batches .ai-usage').textContent;
            return text.includes('1280') && text.includes('50.00%') && !document.querySelector('#ai-editor .ai-usage')"""))
        self.js("document.querySelector('.import-batch-ai').scrollTop=9999")
        self.layout_guide_shot('importStream-2','.import-batches')
        self.layout_guide_shot('importBatches-4', '.import-batch-list')
        # Switching batches preserves both counts. Rejecting the final suggestion hides the suffix.
        click(f'[data-batch-id="{ids[2]}"]')
        self.wait_js("!!document.querySelector('[data-proposal]')")
        click('[data-proposal]');click('[data-ai-op=reject]')
        self.wait_js("document.querySelectorAll('.batch-progress')[2].textContent==='完成 1 件。'")
        click(f'[data-batch-id="{ids[0]}"]')
        self.wait_js("!!document.querySelector('[data-proposal]')")
        click('[data-proposal]');click('[data-ai-op=accept]')
        self.wait_js("document.querySelector('.batch-progress').textContent==='完成 2 件。 待审核 1 条'")
        click('[data-import-save-all]')
        self.wait_js("document.querySelectorAll('#modal [data-import-review]').length===4")
        self.js("document.querySelector('[data-import-review]').open=true")
        self.wait_js("document.querySelector('#modal .edit-diff')")
        shot(3)
        # Fail the second submission once. The first must be removed, the rest must remain retryable.
        self.js("""const read=window.fetch;let submits=0;window.fetch=(url,options)=>{
            if(url==='/api/editor/save' && ++submits===2)return Promise.resolve(new Response(JSON.stringify({error:'暂时失败'}),{status:503}));
            return read(url,options);
        }""")
        click('#modal-submit')
        self.wait_js("!document.querySelector('#modal').open && document.querySelectorAll('[data-batch-id]').length===3")
        self.assertEqual(set(self.service.uploads),set(ids[1:]))
        click('[data-import-save-all]');click('#modal-submit')
        self.wait_js("document.body.dataset.page==='library' && !document.querySelector('#modal').open")
        self.assertTrue(all(uid not in self.service.uploads for uid in ids))
        imported = self.db.list_media(keyword='色彩练习',limit=10)
        self.assertEqual({row["original_name"]: row["imported_at"] for row in imported}, receipts)
        for i in (4,5):
            stage(i,1)
            self.wait_js("document.querySelector('#editor-save')" if i==4 else "document.querySelectorAll('[data-batch-id]').length===2")
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        click('[data-import-choose]')
        self.js("pick(0);pick(1,{shiftKey:true})")
        click('[data-import-run]')
        self.wait_js("calls.length===2 && !!document.querySelector('[data-import-stop]')")
        self.assertFalse(self.js("return !!document.querySelector('[data-import-choose]')"))
        click('[data-ai-op=stop]')
        self.wait_js("document.querySelector('[data-import-choose]') && document.querySelectorAll('.batch-progress')[1].textContent==='未开始'")
        self.assertEqual(self.js("return calls.length"),2)
        click('[data-import-all]')
        self.wait_js("calls.length===3 && !!document.querySelector('[data-import-stop]')")
        self.js("releaseAI()")
        self.wait_js("document.querySelector('.batch-progress').textContent.includes('待审核 1 条')")
        click('[data-import-stop]')
        self.wait_js("!document.querySelector('[data-import-stop]') && !document.querySelector('[data-proposal]').disabled")
        self.assertIn("待审核 1 条",self.js("return document.querySelector('.batch-progress').textContent"))
        click('[data-import-cancel-all]');click('#modal-cancel')
        self.assertEqual(len(self.service.uploads),2)
        click('[data-import-cancel-all]');click('#modal-submit')
        self.wait_js("document.body.dataset.page==='library'")
        self.assertFalse(self.service.uploads)
        self.assertEqual(len(self.db.list_media(keyword='色彩练习',limit=10)),5)

    def test_ai_import_stream_can_save_finished_draft_during_generation(self):
        import base64,io
        from hashlib import sha256
        store=self.service.ai_connections
        self.addCleanup(store.path.unlink,missing_ok=True)
        store.change(dict(name="流式打标",format="responses",base="http://localhost:11434/v1",model="vision"))
        ids=[]
        for i in range(2):
            out=io.BytesIO()
            Image.new("RGB",(23,19),(190,130,i*70)).save(out,"PNG")
            raw=out.getvalue()
            def cleanup(digest=sha256(raw).hexdigest()):
                row=self.db.get_media_by_sha256(digest)
                if row:self.db.delete_media(row['id'])
            self.addCleanup(cleanup)
            pixels=base64.b64encode(raw).decode()
            self.js(f"""const dt=new DataTransfer();
              dt.items.add(new File([Uint8Array.from(atob('{pixels}'),c=>c.charCodeAt(0))],'stream-{i}.png',{{type:'image/png'}}));
              document.dispatchEvent(new DragEvent('drop',{{dataTransfer:dt,bubbles:true}}))""")
            self.wait_js("document.querySelector('#editor-save')" if not i else "document.querySelectorAll('[data-batch-id]').length===2")
        ids=self.js("return Array.from(document.querySelectorAll('[data-batch-id]'),b=>b.dataset.batchId)")
        for uid in ids:self.addCleanup(self.service.release_upload,uid)
        release=threading.Event()
        def model(profile,path,body):
            profile["activity"]("output",'{"item":1,"suggestions":[{"action":"add","name":"Tag 009","category":"Many tags","reason":"颜色明显"}]}\n')
            if not release.wait(30):raise ValueError("等待超时")
            profile["activity"]("output",'{"item":2,"suggestions":[]}\n')
            profile["token_counts"].update(input=99,output=33)
            return "stream"
        with patch.object(ai_api,"request",side_effect=model) as requests:
            self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
            self.js("""document.querySelector('.batch-limits').open=true;
              const n=document.querySelector('[data-limit=max_images]');n.value='1';n.dispatchEvent(new Event('input',{bubbles:true}));
              document.querySelector('[data-estimate]').scrollIntoView({block:'nearest'})""")
            self.layout_guide_shot('batchCapacity-1','.import-batches')
            self.js("document.querySelector('[data-estimate]').click()")
            self.wait_js("document.querySelector('.batch-estimate')?.textContent.includes('预计 2 次请求')")
            requests.assert_not_called()
            self.layout_guide_shot('batchCapacity-2','.import-batches')
            self.js("""const n=document.querySelector('[data-limit=max_images]');n.value='2';n.dispatchEvent(new Event('input',{bubbles:true}));
              document.querySelector('[data-import-all]').click()""")
            try:
                self.wait_js("document.querySelector('[data-import-stop]') && document.querySelector('[data-proposal]')?.disabled===false")
                self.js("document.querySelector('[data-proposal]').click();document.querySelector('[data-ai-op=accept]').click()")
                self.wait_js("document.querySelector('#editor-current-tags').textContent.includes('Tag 009')")
                self.js("document.querySelector('#editor-save').click()")
                self.wait_js("document.querySelector('#modal').open")
                self.js("document.querySelector('#modal-submit').click()")
                self.wait_js("document.querySelectorAll('[data-batch-id]').length===1 && document.querySelector('[data-import-stop]')")
                self.assertNotIn(ids[0],self.service.uploads)
                self.assertIn(ids[1],self.service.uploads)
            finally:release.set()
            self.wait_js("document.querySelector('.import-batches .ai-usage')?.textContent.includes('99')")
            requests.assert_called_once()
            self.assertEqual(len(requests.call_args.args[2]["input"]),3)
            self.assertFalse(self.js("return !!document.querySelector('#ai-editor .ai-usage')"))
            self.assertEqual(self.js("return document.querySelector('.batch-progress').textContent"),"完成 1 件。")

    def test_two_quick_local_drops_keep_both_batches(self):
        import base64
        import io
        image=io.BytesIO()
        Image.new('RGB',(8,4),'#914531').save(image,'PNG')
        content=base64.b64encode(image.getvalue()).decode()
        self.js(f"const pixels=Uint8Array.from(atob('{content}'),c=>c.charCodeAt(0));"
                "for(const name of ['one.png','two.png']){const transfer=new DataTransfer();"
                "transfer.items.add(new File([pixels],name,{type:'image/png'}));"
                "document.dispatchEvent(new DragEvent('drop',{dataTransfer:transfer,bubbles:true}));}")
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===2")
        batch_ids=self.js("return [...document.querySelectorAll('[data-batch-id]')].map(n=>n.dataset.batchId)")
        for uid in batch_ids:self.addCleanup(self.service.release_upload, uid)
        for name in ('one.png','two.png'):
            self.wait_js(f"document.querySelector('[data-field=original_name]')?.value==='{name}'")
            self.js("document.querySelector('[data-editor=cancel]').click()")
            self.answer_dialog()
        self.wait_js("document.body.dataset.page==='library'")
        self.assertTrue(all(uid not in self.service.uploads for uid in batch_ids))

    def test_multi_import_workspace_keeps_drafts_and_selected_ai_scope(self):
        from test_capture import CaptureTests
        store = self.service.ai_connections
        self.addCleanup(store.path.unlink, missing_ok=True)
        store.change(dict(name="示例视觉连接", format="responses", base="http://localhost:11434/v1", model="vision"))
        self.open_editor()
        self.js("const n=document.querySelector('[data-field=notes]');n.value='临时备注';n.dispatchEvent(new Event('input',{bubbles:true}))")
        ids = []
        creator = "批次工作区测试发布者"
        def cleanup_creator():
            author = self.db.find_author(creator)
            if author:
                self.db.delete_author(author['id'])
        if not self.db.find_author(creator):
            self.addCleanup(cleanup_creator)
        for title in ("蓝色样片", "配色参考"):
            payload = CaptureTests.payload(self, count=1)
            payload["author"]["name"] = creator
            payload.update(title=title, tags=["靛蓝"] if ids else [])
            uid = CaptureTests.upload(self, payload)
            self.addCleanup(self.service.release_upload, uid)
            self.service.capture_finish(uid)
            ids.append(uid)
        digest=next(iter(self.service.uploads[ids[0]]['digests'].values()))
        original=self.db.get_media_by_sha256(digest)
        def cleanup_media():
            if not original and (row:=self.db.get_media_by_sha256(digest)):
                self.db.delete_media(row['id'])
        self.addCleanup(cleanup_media)
        self.wait_js("!document.querySelector('#capture-banner').hidden")
        self.assertFalse(self.js("return !!document.querySelector('.import-batches')"))
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.wait_js("document.querySelector('#action-confirm')?.open")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Escape)
        self.wait_js("!document.querySelector('#action-confirm')")
        self.assertEqual(self.js("return document.querySelector('[data-field=notes]').value"), '临时备注')
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.wait_js("document.activeElement.matches('#action-confirm [value=accept]')")
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Return)
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===2")
        self.js("const n=document.querySelector('[data-field=notes]');n.value='第一批草稿';n.dispatchEvent(new Event('input',{bubbles:true}))")
        def switch(index):
            self.js(f"document.querySelector('[data-batch-id=\"{ids[index]}\"]').click()")
            self.wait_js(f"location.hash.includes('{ids[index]}')")
        switch(1)
        self.assertNotEqual(self.js("return document.querySelector('[data-field=notes]').value"), "第一批草稿")
        self.js("document.querySelector('[data-import-choose]').click();"
                "document.querySelectorAll('[data-import-check]')[1].click()")
        self.wait_js("document.querySelector('[data-ai-op=run]')?.disabled===false")
        reply = {"output":[{"content":[{"type":"output_text","text":'{"suggestions":[{"action":"add","name":"蓝色","category":"general","reason":"颜色明显"}]}'}]}]}
        def mode(value):
            self.js(f"const s=document.querySelector('[data-ai-mode]');s.value='{value}';s.dispatchEvent(new Event('change',{{bubbles:true}}))")
        mode('tags_only')
        self.js("""const rule=document.querySelector('[data-ai-rule]');rule.value='accurate';
            rule.dispatchEvent(new Event('change',{bubbles:true}));document.querySelector('[data-ai-compact]').click()""")
        self.js("document.querySelectorAll('[data-import-check]')[0].dispatchEvent(new MouseEvent('click',{bubbles:true,ctrlKey:true}))")
        classification='{"suggestions":[{"action":"move","category":"颜色","name":"靛蓝","reason":"这是颜色名"}]}'
        with patch.object(ai_api,"request",return_value={"output":[{"content":[{"type":"output_text","text":classification}]}]}) as text_model:
            self.js("document.querySelector('[data-import-run]').click()")
            self.wait_js("document.querySelector('.import-batch-list').textContent.includes('没有现有标签') && document.querySelector('.ai-proposal')?.textContent.includes('靛蓝')")
            text_model.assert_called_once()
            self.assertNotIn('input_image', json.dumps(text_model.call_args.args[2]))
            messages=text_model.call_args.args[2]["input"]
            self.assertIn("逐项核对依据",messages[0]["content"])
            self.assertEqual(json.loads(messages[1]["content"][0]["text"].split("Input data:\n")[1])["current"],
                             [dict(name="靛蓝",category="")])
        switch(0)
        self.assertEqual(self.js("return document.querySelector('[data-ai-mode]').value"),'tags_only')
        switch(1)
        self.js("document.querySelector('[data-import-choose]').click();document.querySelectorAll('[data-import-check]')[1].click()")
        mode('media')
        self.assertEqual(self.js("return document.querySelector('[data-ai-rule]').value"),'accurate')
        self.assertFalse(self.js("return document.querySelector('[data-ai-compact]').checked"))
        with patch.object(ai_api, "request", return_value=reply) as infer:
            self.js("document.querySelector('[data-import-run]').click()")
            self.wait_js("document.querySelector('.import-batch-list').textContent.includes('完成 1 件')")
            self.assertEqual(infer.call_count, 1)
        self.assertTrue(self.js("return !!document.querySelector('.ai-proposal')"))
        switch(0)
        self.assertEqual(self.js("return document.querySelector('[data-field=notes]').value"), "第一批草稿")
        self.assertFalse(self.js("return !!document.querySelector('.ai-proposal')"))
        self.assertEqual(self.js("return document.querySelector('[data-ai-mode]').value"),'tags_only')
        mode('media')
        with patch.object(ai_api, "request", return_value=reply) as repeated:
            self.js("document.querySelector('[data-import-all]').click()")
            self.wait_js("document.querySelectorAll('.batch-progress').length===2 && [...document.querySelectorAll('.batch-progress')].every(n=>n.textContent.includes('完成 1 件')) && !!document.querySelector('.ai-proposal')")
            self.assertEqual(repeated.call_count, 1)  # The second batch already has its own receipt.
        switch(1)
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.answer_dialog()
        self.wait_js("document.querySelectorAll('[data-batch-id]').length===1")
        self.assertIn(ids[0], self.service.uploads)
        self.assertNotIn(ids[1], self.service.uploads)
        self.assertEqual(self.js("return document.querySelector('[data-field=notes]').value"), "第一批草稿")
        self.js("document.querySelector('#editor-save').click()")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("document.body.dataset.page==='library'")
        self.assertNotIn(ids[0], self.service.uploads)
        self.assertEqual(self.db.get_media_by_sha256(digest)['notes'], '第一批草稿')

    def test_removing_existing_import_member_keeps_other_edits_and_library_record(self):
        author, existing = self.stage_import_choice(captured=False, existing_first=True)
        self.assertEqual(self.js("return [...document.querySelectorAll('.member-existing')].map(n=>n.closest('.editor-item').dataset.index);"), ["0"])
        self.js("const mode=document.querySelector('#editor-group-mode');mode.value='group';mode.dispatchEvent(new Event('change',{bubbles:true}));document.querySelector('[data-editor=item][data-index=\"1\"]').click();")
        self.assertEqual(self.js("return [...document.querySelectorAll('[data-editor=remove-item]')].map(n=>n.parentElement.className);"), ["import-preview-header"])
        self.assertIn('image-1.png', self.js("return document.querySelector('.import-preview-header').textContent;"))
        self.js("const input=document.querySelector('[data-field=alias]');input.value='Kept draft';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-editor=item][data-index=\"0\"]').click();")
        self.assertIn('image-0.png', self.js("return document.querySelector('.import-preview-header').textContent;"))
        self.js("document.querySelector('.import-preview-header [data-editor=remove-item]').click();")
        self.wait_js("document.querySelectorAll('.editor-item').length===1")
        self.assertEqual(self.js("return document.querySelector('[data-field=alias]').value;"), "Kept draft")
        self.assertFalse(self.js("return !!document.querySelector('#editor-group-mode,.member-existing');"))
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertIn("将导入 1 份媒体", self.js("return document.querySelector('#modal-body').textContent;"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("document.body.dataset.page==='library'")
        kept, = self.db.list_media_ids_for_author(self.db.find_author(author)['id'])
        self.assertEqual(self.db.get_media(kept)['alias'], 'Kept draft')
        self.assertIsNone(self.db.get_media(kept)['group_id'])
        self.assertEqual(self.db.get_media(existing)['alias'], 'Previously curated')

    def test_removing_current_then_last_member_leaves_an_empty_import(self):
        self.stage_import_choice(captured=True)
        self.js("document.querySelector('[data-editor=remove-item]').click();")
        self.wait_js("document.querySelectorAll('.editor-item').length===1")
        self.assertIn(' · 2', self.js("return document.querySelector('[data-field=alias]').value;"))
        self.js("document.querySelector('[data-editor=remove-item]').click();")
        self.wait_js("document.querySelector('.editor-heading h2')?.textContent==='没有待导入的媒体'")
        self.assertFalse(self.js("return !!document.querySelector('#editor-save');"))
        self.js("document.querySelector('[data-editor=cancel]').click();")
        self.wait_js("document.body.dataset.page==='library'")
        self.assertFalse(self.service.uploads)

    def test_remove_preview_after_changing_import_page_and_folder(self):
        import io
        uid = self.service.upload_start()['upload_id']
        self.addCleanup(self.service.release_upload, uid)
        raw = (paths.MEDIA_DIR / 'single.png').read_bytes()
        for i in range(31):
            name = 'extra/last.png' if i == 30 else f'pages/page-{i}.png'
            self.service.upload_file(uid, name, io.BytesIO(raw), len(raw))
        self.js(f"location.hash='#edit?upload={uid}';")
        self.wait_js("document.querySelectorAll('.editor-item').length===30")
        self.js("document.querySelector('#editor-list-pages [aria-label=下一页]').click();")
        self.assertEqual(self.js("return document.querySelector('.import-preview-header span').textContent;"), 'last.png')
        self.js("const s=document.querySelector('#editor-folder');s.value='extra';s.dispatchEvent(new Event('change',{bubbles:true}));")
        self.js("document.querySelector('[data-editor=remove-item]').click();")
        self.wait_js("document.querySelectorAll('.editor-item').length===30")
        self.assertEqual(self.js("return document.querySelector('.import-preview-header span').textContent;"), 'page-29.png')
        self.assertEqual(self.js("return document.querySelector('.editor-item.active .member-name').textContent;"), 'page-29.png')
        self.assertEqual(len(self.service.uploads[uid]['files']), 30)

    def test_capture_import_can_choose_individual_and_keep_choice_between_members(self):
        author,_=self.stage_import_choice(captured=True)
        self.assertEqual(self.js("return document.querySelector('#editor-group-mode').value;"),'group')
        self.js("document.querySelector('#editor-group-mode + .select-control button').click();")
        self.wait_js("document.querySelector('.select-popup [role=option]')")
        self.js("[...document.querySelectorAll('.select-popup [role=option]')].find(n=>n.textContent==='作为独立媒体').click();")
        self.assertTrue(self.js("return document.querySelector('#editor-group-name-field').hidden;"))
        self.js("document.querySelector('[data-editor=item][data-index=\"1\"]').click();")
        self.assertEqual(self.js("return document.querySelector('#editor-group-mode').value;"),'individual')
        self.view.resize(520,850);QTest.qWait(100)
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=document.documentElement.clientWidth+2;"))
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertIn('作为独立媒体，不创建组',self.js("return document.querySelector('#modal-body').textContent;"))
        self.assertIsNone(self.db.find_author(author))
        self.js("document.querySelector('#modal-cancel').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.assertEqual(self.js("return document.querySelector('#editor-group-mode').value;"),'individual')
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && document.body.dataset.page!=='edit'")
        mids=self.db.list_media_ids_for_author(self.db.find_author(author)['id'])
        self.assertEqual(len(mids),2)
        self.assertTrue(all(self.db.get_media(mid)['group_id'] is None for mid in mids))
        self.assertTrue(all(self.db.get_media(mid)['published_at']=='2026-11-12T12:34:56Z' for mid in mids))

    def test_local_import_can_choose_group_and_review_name(self):
        author,existing_id=self.stage_import_choice(captured=False, existing_first=True)
        self.assertEqual(self.js("return document.querySelector('#editor-group-mode').value;"),'individual')
        self.assertTrue(self.js("return document.querySelector('#editor-group-name-field').hidden;"))
        self.js("document.querySelector('#editor-group-mode + .select-control button').click();")
        self.wait_js("document.querySelector('.select-popup [role=option]')")
        self.js("[...document.querySelectorAll('.select-popup [role=option]')].find(n=>n.textContent==='组成一个组').click();const input=document.querySelector('#editor-group-name');input.value='Local <UI> collection';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-editor=item][data-index=\"1\"]').click();")
        self.assertEqual(self.js("return [document.querySelector('#editor-group-mode').value,document.querySelector('#editor-group-name').value,document.querySelector('#editor-group-name-field').hidden];"),['group','Local <UI> collection',False])
        self.assertFalse(self.js("return !!document.querySelector('[data-ai-member]')"))
        self.js("document.querySelector('#editor-ai-tool > summary').click();const s=document.querySelector('[data-ai-scope]');s.value='selected';s.dispatchEvent(new Event('change',{bubbles:true}));document.querySelector('[data-ai-member]').click()")
        self.assertEqual(self.js("return document.querySelectorAll('[data-ai-member]').length"),2)
        self.js("document.querySelector('[data-editor=item][data-index=\"0\"]').click()")
        self.assertTrue(self.js("return document.querySelector('#editor-ai-tool').open && document.querySelector('[data-ai-member]').checked"))
        self.js("const s=document.querySelector('[data-ai-scope]');s.value='all';s.dispatchEvent(new Event('change',{bubbles:true}));document.querySelector('[data-editor=item][data-index=\"1\"]').click()")
        self.assertFalse(self.js("return !!document.querySelector('[data-ai-member]')"))
        self.assertIsNone(self.db.find_author(author))
        self.js("document.querySelector('#editor-new-tag').value='Second imported image';document.querySelector('[data-editor=new-tag]').click()")
        self.assertIsNone(self.db.find_tag('Second imported image',None))
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertIn('组成一个组：Local <UI> collection',self.js("return document.querySelector('#modal-body').textContent;"))
        self.assertTrue(self.js("return document.querySelector('#editor-include-existing').checked;"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && document.body.dataset.page!=='edit'")
        mids=self.db.list_media_ids_for_author(self.db.find_author(author)['id'])
        groups=[self.db.get_media(mid) for mid in mids if self.db.get_media(mid)['media_type']=='group']
        self.assertEqual(len(groups),1)
        self.assertEqual(groups[0]['original_name'],'Local <UI> collection')
        members=self.db.get_group_media_ids(groups[0]['id'])
        self.assertEqual([self.db.get_media(mid)['original_name'] for mid in members],['image-0.png','image-1.png'])
        self.assertEqual(members[0],existing_id)
        self.assertEqual(self.db.get_media(existing_id)['alias'],'Previously curated')
        gid=groups[0]['id']
        self.wait_js(f"document.querySelector('.media-card[data-id=\"{gid}\"] .group-count')?.textContent==='2 项'")
        self.wait_js("document.querySelector('#toast').textContent.includes('已创建组')")
        cards=self.js("return [...document.querySelectorAll('#media-grid .media-card')].map(card=>Number(card.dataset.id));")
        self.assertFalse(set(members).intersection(cards))
        self.assertEqual(cards.count(gid),1)
        tag=self.db.find_tag('Second imported image',None)['id']
        self.addCleanup(self.db.delete_tag,tag)
        self.assertIn(tag,self.db.get_tag_ids_for_media(members[1]))
        self.assertNotIn(tag,self.db.get_tag_ids_for_media(members[0]))

    def test_capture_import_reports_when_too_few_new_pages_can_form_a_group(self):
        author,existing_id=self.stage_import_choice(captured=True, existing_first=True)
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertFalse(self.js("return document.querySelector('#editor-include-existing').checked;"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("document.body.dataset.page==='library' && document.querySelector('#toast').textContent.includes('未创建组')")
        mids=self.db.list_media_ids_for_author(self.db.find_author(author)['id'])
        self.assertEqual(len(mids),1)
        self.assertIsNone(self.db.get_media(mids[0])['group_id'])
        self.assertIsNone(self.db.get_media(existing_id)['group_id'])
        self.js("location.hash='#tasks';")
        self.wait_js("[...document.querySelectorAll('.task-row')].some(row=>row.textContent.includes('未创建组'))")

    def test_editor_member_switch_preserves_list_scroll_and_draft(self):
        mids = self.members[:35]
        old_alias = self.db.get_media(mids[10])["alias"]
        self.js(f"location.hash='#edit?ids={','.join(map(str,mids))}';")
        self.wait_js("document.querySelectorAll('#editor-item-list .editor-item').length===30")
        for width, height in ((1280, 800), (520, 850)):
            with self.subTest(width=width):
                self.view.resize(width, height)
                QTest.qWait(100)
                self.js("document.querySelector('.editor-items').scrollTop=500;")
                before = self.js("return document.querySelector('.editor-items').scrollTop;")
                self.assertGreater(before, 100)
                self.js("document.querySelector('[data-editor=item][data-index=\"10\"]').click();")
                self.wait_js("document.querySelector('.editor-item.active')?.dataset.index==='10' && document.querySelector('.editor-preview img')?.naturalWidth===80")
                self.assertAlmostEqual(self.js("return document.querySelector('.editor-items').scrollTop;"), before, delta=1)
                self.js("const input=document.querySelector('[data-field=alias]');input.value='Member draft';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-editor=item][data-index=\"11\"]').click();")
                self.wait_js("document.querySelector('.editor-item.active')?.dataset.index==='11'")
                self.assertAlmostEqual(self.js("return document.querySelector('.editor-items').scrollTop;"), before, delta=1)
                self.js("document.querySelector('[data-editor=item][data-index=\"10\"]').click();")
                self.wait_js("document.querySelector('.editor-item.active')?.dataset.index==='10'")
                self.assertEqual(self.js("return document.querySelector('[data-field=alias]').value;"), "Member draft")
                self.assertAlmostEqual(self.js("return document.querySelector('.editor-items').scrollTop;"), before, delta=1)
        self.assertEqual(self.db.get_media(mids[10])["alias"], old_alias)
        self.js("document.querySelector('#editor-list-pages [aria-label=下一页]').click();document.querySelector('.editor-items').scrollTop=80;")
        self.wait_js("document.querySelectorAll('#editor-item-list .editor-item').length===5")
        before = self.js("return document.querySelector('.editor-items').scrollTop;")
        self.assertGreater(before, 0)
        self.js("document.querySelector('[data-editor=item][data-index=\"31\"]').click();")
        self.wait_js("document.querySelector('.editor-item.active')?.dataset.index==='31'")
        self.assertAlmostEqual(self.js("return document.querySelector('.editor-items').scrollTop;"), before, delta=1)
        self.assertEqual(self.js("return document.querySelectorAll('#editor-item-list .editor-item').length;"), 5)

    def test_bulk_panel_opens_up_and_help_stays_beside_its_action(self):
        self.js(f"location.hash='#edit?ids={self.gid}';")
        self.wait_js("document.querySelectorAll('.editor-item').length===31")
        summary = '.editor-bulk > summary .editor-tool-title'
        def column_bounds():
            return self.js("""return ['.editor-sidebar','#editor-item-list','#editor-ai-tool','.editor-bulk','.editor-content'].map(s=>{
                const r=document.querySelector(s).getBoundingClientRect();return [r.left,r.right];
            })""")
        def check_columns(bounds):
            actual=column_bounds()
            for before,after in zip(bounds,actual):
                for x,y in zip(before,after):
                    self.assertAlmostEqual(x,y,delta=1)
            for tool in actual[2:4]:
                for edge,expected in zip(tool,actual[1]):
                    self.assertAlmostEqual(edge,expected,delta=1)
        for width in (1280, 1000, 520):
            with self.subTest(width=width):
                self.view.resize(width,800)
                self.wait_js(f'innerWidth==={width}')
                self.js("""document.querySelector('.editor-bulk').open=false;
                    document.querySelector('.editor-items').scrollTop=0;
                    window.bulkLayoutReady=false;
                    requestAnimationFrame(()=>requestAnimationFrame(()=>window.bulkLayoutReady=true));""")
                self.wait_js('window.bulkLayoutReady')
                bounds=column_bounds()
                check_columns(bounds)
                self.assertTrue(self.js("""const a=document.querySelector('#editor-ai-tool'), b=document.querySelector('.editor-bulk');
                    const r=a.getBoundingClientRect(), s=b.getBoundingClientRect();
                    return a.parentElement===b.parentElement && Math.abs(r.left-s.left)<1 && r.bottom<=s.top+1;"""))
                top = self.js("return document.querySelector('.editor-bulk summary').getBoundingClientRect().top;")
                self.assertLessEqual(self.js("return document.querySelector('.editor-bulk summary').getBoundingClientRect().bottom;"),800)
                self.js("document.querySelector('.editor-items').scrollTop=400;")
                self.assertAlmostEqual(self.js("return document.querySelector('.editor-bulk summary').getBoundingClientRect().top;"),top,delta=1)
                self.pointer_click(summary)
                self.wait_js("document.querySelector('.editor-bulk').open")
                check_columns(bounds)
                self.assertLess(self.js("return document.querySelector('.editor-bulk summary').getBoundingClientRect().top;"),top-30)
                for action,topic in (('bulk-notes','bulkNotes'),('bulk-favorite','bulkFavorite')):
                    button=f'[data-editor={action}]'
                    tip=button+' + .help-anchor .help-tip'
                    self.js(f"""document.querySelector('{tip}').scrollIntoView({{block:'nearest'}});
                        window.bulkLayoutReady=false;
                        requestAnimationFrame(()=>requestAnimationFrame(()=>window.bulkLayoutReady=true));""")
                    self.wait_js('window.bulkLayoutReady')
                    self.assertTrue(self.js(f"const r=document.querySelector('{tip}').getBoundingClientRect(), b=document.querySelector('{button}').getBoundingClientRect();return r.left>b.right && r.top>=b.top && r.bottom<=b.bottom && document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===document.querySelector('{tip}');"))
                    self.pointer_click(tip)
                    self.wait_js(f"document.querySelector('.help-tip[aria-expanded=true]')?.dataset.guideTopic==='{topic}' && document.querySelector('.help-guide-link')?.hash==='#{topic}' && document.querySelector('.help-tooltip')?.textContent.includes('保存编辑页后生效')")
                    QTest.keyClick(self.view.focusProxy(),Qt.Key.Key_Escape)
                    self.wait_js("!document.querySelector('.help-popover')")
                self.pointer_click(summary)
                self.wait_js("!document.querySelector('.editor-bulk').open")
                self.pointer_click('#editor-ai-tool > summary .editor-tool-title')
                self.wait_js("document.querySelector('#editor-ai-tool').open")
                check_columns(bounds)
                self.assertTrue(self.js("""const items=document.querySelector('.editor-items').getBoundingClientRect(),
                    tool=document.querySelector('#ai-editor').getBoundingClientRect(), bulk=document.querySelector('.editor-bulk').getBoundingClientRect();
                    return items.height>35 && tool.height>40 && tool.bottom<=bulk.top+1 && document.documentElement.scrollWidth<=innerWidth+2;"""))
                self.pointer_click('#editor-ai-tool > summary .editor-tool-title')
                self.wait_js("!document.querySelector('#editor-ai-tool').open")
                check_columns(bounds)

    def test_bulk_footer_fits_viewport_at_browser_zoom(self):
        self.view.resize(1700,900)
        self.page.setZoomFactor(1.5)
        self.js(f"location.hash='#edit?ids={self.gid}';")
        self.wait_js("document.querySelectorAll('.editor-item').length===31")
        def check_footer():
            self.wait_js("""(() => {
                const bounds=document.querySelector('.editor-bulk').getBoundingClientRect();
                const list=document.querySelector('#editor-item-list').getBoundingClientRect();
                const height=document.documentElement.clientHeight;
                return Math.abs(bounds.right-list.right)<=1 && Math.abs(bounds.left-list.left)<=1 &&
                    bounds.top>=0 && bounds.bottom<=height && bounds.bottom>=height-24;
            })()""")

        self.assertEqual(self.js("return scrollY;"),0)
        check_footer()
        self.js("document.querySelector('#editor-ai-tool > summary').click();")
        check_footer()
        self.js("document.querySelector('.editor-bulk summary').click();")
        check_footer()
        self.js("window.scrollTo(0,240);")
        self.wait_js("scrollY>150")
        check_footer()
        self.view.resize(1500,680)
        self.wait_js("innerHeight<500")
        check_footer()
        self.js("window.scrollTo(0,0);")
        self.wait_js("scrollY===0")
        check_footer()

    def test_cancel_upload_while_starting_or_waiting_for_preview(self):
        import base64
        png = base64.b64encode((paths.MEDIA_DIR / 'single.png').read_bytes()).decode('ascii')
        for endpoint in ('/api/upload/start', '/api/upload/preview'):
            with self.subTest(endpoint=endpoint):
                self.js("""
                    const realFetch=window.fetch.bind(window);
                    window.releaseUpload=null;
                    window.discarded=false;
                    window.uploadSettled=false;
                    window.fetch=async (path,...args)=>{
                        const response=await realFetch(path,...args);
                        if(path==='/api/upload/start')window.testUploadId=(await response.clone().json()).upload_id;
                        if(path==='/api/upload/discard')window.discarded=response.ok;
                        if(path===%s){
                            const data=await response.json();
                            response.json=async()=>{
                                await new Promise(resolve=>{window.releaseUpload=resolve;});
                                setTimeout(()=>{window.uploadSettled=true;},0);
                                return data;
                            };
                        }
                        return response;
                    };
                    window.restoreFetch=()=>{window.fetch=realFetch;};
                    const transfer=new DataTransfer();
                    const bytes=Uint8Array.from(atob(%s),c=>c.charCodeAt(0));
                    transfer.items.add(new File([bytes],'fixture.png',{type:'image/png'}));
                    const picker=document.querySelector('#file-picker');
                    picker.files=transfer.files;
                    picker.dispatchEvent(new Event('change'));
                """ % (json.dumps(endpoint), json.dumps(png)))
                self.wait_js("window.releaseUpload && document.querySelector('#modal').open")
                uid = self.js("return window.testUploadId;")
                self.addCleanup(self.service.release_upload, uid)
                self.pointer_click('#modal-cancel')
                self.wait_js("!document.querySelector('#modal').open")
                self.js("window.releaseUpload();")
                self.wait_js("window.discarded && window.uploadSettled")
                self.assertFalse(self.js("return location.hash.startsWith('#edit');"))
                self.assertNotIn(uid, self.service.uploads)
                self.js("window.restoreFetch();")

    def test_root_folder_bulk_edit_excludes_subfolders(self):
        import io
        uid=self.service.upload_start()['upload_id']
        self.addCleanup(self.service.release_upload,uid)
        raw=(paths.MEDIA_DIR/'single.png').read_bytes()
        for name in ('root.png','child/nested.png'):
            self.service.upload_file(uid,name,io.BytesIO(raw),len(raw))
        self.js(f"location.hash='#edit?upload={uid}';")
        self.wait_js("document.querySelectorAll('.editor-item').length===2")
        self.js("const s=document.querySelector('#editor-folder');s.value=[...s.options].find(o=>o.textContent==='根目录').value;s.dispatchEvent(new Event('change',{bubbles:true}));")
        self.assertEqual(self.js("return [...document.querySelectorAll('.editor-item .member-name')].map(n=>n.textContent);"),['root.png'])
        self.js("document.querySelector('.editor-item').click();document.querySelector('[data-field=notes]').value='Root only';document.querySelector('.editor-bulk summary').click();document.querySelector('[data-editor=bulk-notes]').click();const s=document.querySelector('#editor-folder');s.selectedIndex=0;s.dispatchEvent(new Event('change',{bubbles:true}));")
        self.js("[...document.querySelectorAll('.editor-item')].find(n=>n.querySelector('.member-name').textContent==='nested.png').click();")
        self.assertTrue(self.js("return document.querySelector('.editor-bulk').open;"))
        self.assertEqual(self.js("return document.querySelector('[data-field=notes]').value;"),'')

    def test_input_focus_and_select_popup_scroll_are_unobstructed(self):
        self.open_editor()
        styles=self.js("return [...document.querySelectorAll('#editor-page input:not([type=checkbox]),#editor-page textarea')].map(input=>{input.focus({preventScroll:true});const style=getComputedStyle(input);return [style.outlineStyle,style.boxShadow];});")
        self.assertTrue(all(value==['none','none'] for value in styles),styles)
        self.js("document.querySelector('.editor-tag-settings').open=true;const trigger=document.querySelector('#editor-setting-tag + .select-control button');trigger.scrollIntoView({block:'center'});")
        QTest.qWait(50)
        self.js("document.querySelector('#editor-setting-tag + .select-control button').click();")
        self.wait_js("document.querySelector('.select-popup input')")
        self.assertEqual(self.js("const input=document.querySelector('.select-popup input');input.focus();return [getComputedStyle(input).outlineStyle,getComputedStyle(input).boxShadow];"),['none','none'])
        search_top = self.js("return document.querySelector('.select-popup input').getBoundingClientRect().top;")
        self.js("document.querySelector('.select-popup [role=listbox]').scrollTop=150;")
        self.wait_js("document.querySelector('.select-popup [role=listbox]')?.scrollTop===150")
        self.assertEqual(self.js("return document.querySelector('.select-popup input').getBoundingClientRect().top;"),search_top)
        self.js("const pane=document.querySelector('.editor-options');pane.scrollTop=pane.scrollTop>50?pane.scrollTop-50:pane.scrollTop+50;")
        self.wait_js("(()=>{const popup=document.querySelector('.select-popup');if(!popup)return true;const p=popup.getBoundingClientRect(),a=document.querySelector('#editor-setting-tag + .select-control').getBoundingClientRect();return Math.abs(p.top-a.bottom-4)<3||Math.abs(p.bottom-a.top+4)<3;})()")
        self.js("window.dispatchEvent(new Event('resize'));")
        self.wait_js("!document.querySelector('.select-popup')")

    def test_category_color_changes_are_reviewed_and_tags_display_it(self):
        cid=self.db.save_web_category('UI color category',color='#aa33bb')
        tid=self.db.get_or_create_tag('UI colored tag',cid)
        self.addCleanup(self.db.delete_category,cid);self.addCleanup(self.db.delete_tag,tid)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tid}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js(f"document.querySelector('[data-category=\"{cid}\"]')")
        self.js(f"document.querySelector('[data-category=\"{cid}\"]').click();document.querySelector('[data-tag-action=rename-category]').click();")
        self.js("const color=document.querySelector('#inline-category-color');color.value='#224466';color.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-tag-action=inline-save]').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertEqual(self.db.get_category_color(cid),'#aa33bb')
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('#224466');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open && !document.querySelector('#inline-category-color')")
        self.assertEqual(self.db.get_category_color(cid),'#224466')
        self.assertEqual(self.js(f"return document.querySelector('[data-category=\"{cid}\"] .category-colored').style.getPropertyValue('--category-bg');"),'#224466')
        self.assertEqual(self.js(f"return getComputedStyle(document.querySelector('[data-edit-tag=\"{tid}\"]')).backgroundColor;"),'rgb(34, 68, 102)')
        if os.environ.get('MFM_TEST_PREVIEW_DIR'):
            QTest.qWait(80)
            self.view.grab().save(os.path.join(os.environ['MFM_TEST_PREVIEW_DIR'],'category-colors.png'))
        self.js("document.querySelector('[data-route=library]').click();")
        self.wait_js("document.querySelectorAll('.media-card').length===5")
        self.open_editor();self.editor_tag_search('UI colored tag')
        self.assertEqual(self.js("return document.querySelector('#editor-tags .category-colored').style.getPropertyValue('--category-bg');"),'#224466')
        self.js(f"document.querySelector('#editor-tags [data-pick-tag=t{tid}]').click();")
        self.assertEqual(self.js(f"return getComputedStyle(document.querySelector('#editor-current-tags [data-pick-tag=t{tid}]')).backgroundColor;"),'rgb(34, 68, 102)')
        self.js("document.querySelector('#editor-new-tag').value='UI unclassified';document.querySelector('[data-editor=new-tag]').click();")
        self.assertTrue(self.js("return !!document.querySelector('#editor-current-tags .category-colored.uncategorized');"))

    def test_publication_time_placeholder_manual_edit_and_second_precision(self):
        old=self.db.get_media(self.single)['published_at']
        self.addCleanup(lambda:self.db.save_editor([dict(id=self.single,published_at=old)]))
        self.db.save_editor([dict(id=self.single,published_at=None)])
        self.js(f"document.querySelector('[data-open=\"{self.single}\"]').click();")
        self.wait_js("document.querySelector('#detail').open")
        self.assertEqual(self.js("return [...document.querySelectorAll('.detail-meta div')].find(n=>n.querySelector('dt').textContent==='上传时间').querySelector('dd').textContent;"),'—')
        self.js("document.querySelector('[data-action=detail-close]').click();")
        self.db.save_editor([dict(id=self.single,published_at='2026-11-12T12:34:56Z')])
        self.open_editor()
        self.js("const notes=document.querySelector('[data-field=notes]');notes.value='precision preserved';notes.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('#modal').open")
        self.assertEqual(self.db.get_media(self.single)['published_at'],'2026-11-12T12:34:56Z')
        self.open_editor()
        expected=self.js("const input=document.querySelector('[data-field=published_at]');input.value='2026-11-10T11:22';input.dispatchEvent(new InputEvent('input',{bubbles:true}));return new Date(input.value).toISOString().replace('.000Z','Z');")
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('上传时间');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('#modal').open")
        self.assertEqual(self.db.get_media(self.single)['published_at'],expected)

    def test_category_background_contrast_in_both_themes_and_selected_states(self):
        import re
        palette=['#000000','#ffffff','#777777','#757575','#224466','#ffff00','#00ffff','#0000ff','#ff0000','#00ff00','#ff00ff','#aabbcc']
        self.js("window.__paletteReady=false;import(new URL('/media-meta.js',location.href).href).then(({applyCategoryColor})=>{const host=document.createElement('div');host.id='contrast-palette';document.body.append(host);for(const color of "+json.dumps(palette)+"){for(const kind of ['tag-chip','select-option','select-trigger']){const tag=document.createElement('button');tag.className=kind;tag.dataset.expected=color;tag.textContent='かな 한글 Français';applyCategoryColor(tag,'Color',color);host.append(tag);}}window.__paletteReady=true;});")
        self.wait_js('window.__paletteReady')
        def luminance(color):
            rgb=[int(v)/255 for v in re.findall(r'\d+',color)[:3]]
            linear=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in rgb]
            return sum(a*b for a,b in zip(linear,[.2126,.7152,.0722]))
        for dark in (False,True):
            for selected in (False,True):
                values=self.js("document.body.classList.toggle('dark',"+json.dumps(dark)+");return [...document.querySelectorAll('#contrast-palette button')].map(tag=>{tag.classList.toggle('selected',"+json.dumps(selected)+");tag.classList.toggle('focused',"+json.dumps(selected)+");tag.setAttribute('aria-selected',String("+json.dumps(selected)+"));const style=getComputedStyle(tag);return [tag.dataset.expected,style.backgroundColor,style.color];});")
                for expected,background,foreground in values:
                    with self.subTest(dark=dark,selected=selected,color=expected):
                        want=tuple(int(expected[i:i+2],16) for i in (1,3,5))
                        self.assertEqual(tuple(map(int,re.findall(r'\d+',background)[:3])),want)
                        a,b=sorted([luminance(background),luminance(foreground)])
                        self.assertGreaterEqual((b+.05)/(a+.05),4.5)
        self.assertFalse(self.js("return !!document.querySelector('#contrast-palette .category-mark');"))

    def test_settings_logs_are_readable_escaped_and_clearable(self):
        self.service.diagnostics.event('ui-log-fixture',error='<img src=x onerror=alert(1)>',metrics={'comments':3})
        self.js("document.querySelector('[data-route=settings]').click();")
        self.wait_js("document.querySelector('[data-action=logs-view]')")
        self.js("document.querySelector('[data-action=logs-view]').click();")
        self.wait_js("document.querySelector('#diagnostic-log')?.textContent.includes('ui-log-fixture')")
        self.assertFalse(self.js("return !!document.querySelector('#diagnostic-log img');"))
        self.js("document.querySelector('#modal [data-action=logs-clear]').click();")
        self.answer_dialog()
        self.wait_js("document.querySelector('#diagnostic-log').textContent==='暂无日志'")
        self.assertEqual(self.service.diagnostics.snapshot()['text'],'')

    def test_error_details_are_visible_inside_the_open_dialog(self):
        self.js("document.querySelector('[data-route=settings]').click()")
        self.wait_js("!!document.querySelector('[data-action=logs-view]')")
        self.js("document.querySelector('[data-action=logs-view]').click()")
        self.wait_js("document.querySelector('#modal').open")
        def unavailable(*args):
            try:
                raise OSError('fixture <raw-detail>')
            except OSError as cause:
                raise RuntimeError('日志读取失败') from cause
        with patch.object(self.service.diagnostics,'snapshot',side_effect=unavailable):
            self.js("document.querySelector('[data-action=logs-refresh]').click()")
            self.wait_js("document.querySelector('#modal #toast:not([hidden])')?.textContent.includes('fixture <raw-detail>')")
            self.assertIn('日志读取失败',self.js("return document.querySelector('#toast').textContent"))
            self.assertFalse(self.js("return !!document.querySelector('#toast raw-detail')"))

    def test_editor_add_tag_by_click_and_enter_in_two_categories(self):
        self.open_editor()
        name = 'Category twin'
        field = '#editor-new-tag'
        add = '[data-editor=new-tag]'
        self.js("document.querySelector('#editor-new-tag').scrollIntoView({block:'center'})")
        self.pointer_click(field)
        QTest.keyClicks(self.view.focusProxy(), name)
        self.pointer_click(add)
        count = f"[...document.querySelectorAll('#editor-current-tags .editor-tag-name')].filter(n=>n.textContent==={json.dumps(name)}).length"
        self.wait_js(count + "===1")
        self.pointer_click(field)
        QTest.keyClicks(self.view.focusProxy(), name)
        self.pointer_click('#editor-new-category')
        self.wait_js("document.activeElement.id==='editor-new-category'")
        QTest.keyClicks(self.view.focusProxy(), 'Twin category')
        self.wait_js("document.querySelector('#editor-new-category').value==='Twin category'")
        self.pointer_click(add)
        self.wait_js(count + "===2")
        self.assertIn('已添加', self.js("return document.querySelector('#editor-tag-status').textContent"))
        self.pointer_click(field)
        QTest.keyClicks(self.view.focusProxy(), name)
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Return)
        self.assertEqual(self.js(f"return {count}"), 2)
        self.assertIn('已在当前标签中', self.js("return document.querySelector('#editor-tag-status').textContent"))
        self.pointer_click(field)
        QTest.keyClicks(self.view.focusProxy(), 'Keyboard tag')
        self.js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true,bubbles:true}))")
        self.assertEqual(self.js("return document.activeElement.value"), 'Keyboard tag')
        QTest.keyClick(self.view.focusProxy(), Qt.Key.Key_Return)
        self.wait_js("document.querySelector('#editor-current-tags').textContent.includes('Keyboard tag')")
        self.assertFalse(any(t['name'] == name for t in self.db.web_taxonomy()[0]))
        self.js("document.querySelector('#editor-save').click()")
        self.wait_js("document.querySelector('#modal').open")
        self.js("document.querySelector('#modal-submit').click()")
        self.wait_js("!location.hash.startsWith('#edit')")
        created = [row for row in self.db.get_tags_for_media(self.single) if row['name'] in (name, 'Keyboard tag')]
        saved = {(row['name'], row['category_name']) for row in created}
        self.assertTrue({(name, None), (name, 'Twin category'), ('Keyboard tag', 'Twin category')} <= saved)
        self.addCleanup(self.db.delete_category, next(row['category_id'] for row in created if row['category_id']))
        for row in created:
            self.addCleanup(self.db.delete_tag, row['id'])

    def test_editor_category_select_type_and_stage_until_save(self):
        self.open_editor()
        self.js("const input=document.querySelector('#editor-new-category');input.focus();")
        self.wait_js("document.querySelector('.category-popup [role=option]')")
        self.assertTrue(self.js("return document.querySelector('.category-popup').textContent.includes('Many tags');"))
        self.js("[...document.querySelectorAll('.category-popup [role=option]')].find(n=>n.textContent==='Many tags').click();document.querySelector('#editor-new-tag').value='Chosen category tag';document.querySelector('[data-editor=new-tag]').click();")
        self.assertEqual(self.js("return document.querySelector('#editor-new-category').value;"), 'Many tags')
        self.js("const input=document.querySelector('#editor-new-category');input.value='Typed editor category';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#editor-new-tag').value='Typed category tag';document.querySelector('[data-editor=new-tag]').click();")
        self.js("const input=document.querySelector('#editor-new-category');input.value='';input.focus();input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.assertTrue(self.js("return [...document.querySelectorAll('.category-popup [role=option]')].some(n=>n.textContent==='Typed editor category');"))
        self.assertNotIn('Typed editor category', [r['name'] for r in self.db.list_categories()])
        self.assertFalse(any(r['name']=='Chosen category tag' for r in self.db.web_taxonomy()[0]))
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open && document.querySelector('.edit-diff')")
        self.assertNotIn('Typed editor category', [r['name'] for r in self.db.list_categories()])
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('#modal').open")
        created = [r for r in self.db.get_tags_for_media(self.single)
                   if r['name'] in ('Chosen category tag', 'Typed category tag')]
        self.addCleanup(self.db.delete_category, next(r['category_id'] for r in created if r['name']=='Typed category tag'))
        for row in created:
            self.addCleanup(self.db.delete_tag, row['id'])
        saved={r['name']:r['category_name'] for r in created}
        self.assertEqual(saved['Chosen category tag'], 'Many tags')
        self.assertEqual(saved['Typed category tag'], 'Typed editor category')

    def test_editor_tag_text_selection_keeps_tag_and_copies_with_keyboard(self):
        self.open_editor()
        name='かなみルボン 한글 français'
        self.js(f"document.querySelector('#editor-new-tag').value={json.dumps(name)};document.querySelector('[data-editor=new-tag]').click();")
        self.js(f"const input=document.querySelector('#editor-tag-query');input.value={json.dumps(name)};input.dispatchEvent(new InputEvent('input',{{bubbles:true}}));[...document.querySelectorAll('#editor-current-tags .editor-tag-name')].find(n=>n.textContent==={json.dumps(name)}).id='copy-current';document.querySelector('#editor-tags .editor-tag-name').id='copy-option';document.addEventListener('copy',event=>{{window.__copiedTag=getSelection().toString();event.preventDefault();}});")
        target=self.view.focusProxy()
        hx,hy=self.js("const r=document.querySelector('.editor-heading h2').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2];")
        QTest.mouseClick(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(hx),round(hy)))
        QTest.qWait(100)
        for selector in ('#copy-current', '#copy-option'):
            self.js(f"getSelection().removeAllRanges();document.querySelector({json.dumps(selector)}).scrollIntoView({{block:'center'}});window.__copiedTag='';")
            QTest.qWait(50)
            x1,y1,x2,y2=self.js(f"const range=document.createRange();range.selectNodeContents(document.querySelector({json.dumps(selector)}));const rects=[...range.getClientRects()],first=rects[0],last=rects.at(-1);return [first.left+1,first.y+first.height/2,last.right-1,last.y+last.height/2];")
            target=self.view.focusProxy()
            QTest.mousePress(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(x1),round(y1)))
            position=QPointF(x2,y2)
            QApplication.sendEvent(target, QMouseEvent(QEvent.Type.MouseMove, position, position, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
            QTest.qWait(60)
            QTest.mouseRelease(target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(round(x2),round(y2)))
            self.assertEqual(self.js('return getSelection().toString();'), name, f'{selector}: {(x1,y1,x2,y2)}')
            self.assertTrue(self.js("return !!document.querySelector('#copy-current');"))
            QTest.keyClick(target, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            self.wait_js(f"window.__copiedTag==={json.dumps(name)}")
        self.js("getSelection().removeAllRanges();document.querySelector('#copy-current').closest('button').click();")
        self.assertFalse(self.js(f"return [...document.querySelectorAll('#editor-current-tags .editor-tag-name')].some(n=>n.textContent==={json.dumps(name)});"))


    def test_annotation_selection_survives_filtering(self):
        self.open_editor()
        label=f'#editor-tags [data-pick-tag="t{self.tags[0]}"] .editor-tag-name'
        self.js(f"document.querySelector({json.dumps(label)}).scrollIntoView({{block:'center'}})")
        self.pointer_click(label)
        self.wait_js(f"document.querySelector('#editor-current-tags [data-pick-tag=\"t{self.tags[0]}\"]')")
        self.js("document.querySelector('#editor-tag-pages [aria-label=下一页]').click()")
        self.wait_js(f"document.querySelector('#editor-tags [data-pick-tag=\"t{self.tags[65]}\"]')")
        self.js(f'document.querySelector(`#editor-tags [data-pick-tag="t{self.tags[65]}"]`).click();document.querySelector(`#editor-save`).click();')
        self.wait_js("document.querySelector('#modal').open && document.querySelector('.edit-diff')")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('#modal').open && document.body.dataset.page!=='edit' && !document.querySelector('#media-grid').hasAttribute('aria-busy')")
        self.assertTrue({self.tags[0],self.tags[65]} <= self.db.get_tag_ids_for_media(self.single))
        self.assertTrue(self.js(f'return document.querySelector(`[data-select="{self.single}"]`).checked;'))

    def test_inline_tag_edit_only_commits_after_diff_confirmation(self):
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('[data-tag-action=edit]')")
        self.js("document.querySelector('[data-tag-action=edit]').click();")
        self.wait_js("document.querySelector('#inline-tag-name')")
        self.assertFalse(self.js("return document.querySelector('#modal').open;"))
        original=self.js("return document.querySelector('#inline-tag-name').value;")
        self.js("const input=document.querySelector('#inline-tag-category');input.value='Inline new category';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-tag-action=inline-save]').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('将新建分类');"))
        self.assertNotIn('Inline new category',[r['name'] for r in self.db.list_categories()])
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open && !document.querySelector('#inline-tag-name')")
        self.assertTrue(any(r['name']==original and r['category_name']=='Inline new category' for r in self.db.web_taxonomy()[0]))

    def test_taxonomy_columns_and_edit_controls_keep_fixed_geometry(self):
        self.view.resize(1700,950)
        self.wait_js('window.innerWidth===1700')
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelectorAll('.taxonomy-grid-table').length===2")
        original=self.js("const row=document.querySelector('[data-tag-row]'),r=row.getBoundingClientRect(),b=row.querySelector('[data-tag-action=edit]').getBoundingClientRect();return [r.x,r.y,r.width,r.height,b.x,b.y,b.width,b.height];")
        self.js("document.querySelector('[data-tag-action=edit]').click();")
        edited=self.js("const row=document.querySelector('#inline-tag-name').closest('tr'),r=row.getBoundingClientRect(),b=row.querySelector('[data-tag-action=inline-save]').getBoundingClientRect();return [r.x,r.y,r.width,r.height,b.x,b.y,b.width,b.height];")
        for before,after in zip(original,edited):self.assertAlmostEqual(before,after,delta=1,msg=f'{original} -> {edited}')
        self.js("document.querySelector('[data-tag-action=inline-cancel]').click();")
        self.js(f"document.querySelector('[data-category=\"{self.category}\"]').click();")
        self.wait_js("document.querySelectorAll('.taxonomy-grid-table').length===3")
        self.assertFalse(self.js("return [...document.querySelectorAll('.taxonomy-grid-table th')].some(th=>th.textContent==='所属分类');"))
        self.js("document.querySelector('[data-tag-action=edit]').click();")
        self.assertFalse(self.js("return !!document.querySelector('#inline-tag-category');"))
        self.js("document.querySelector('[data-tag-action=inline-cancel]').click();")
        if os.environ.get('MFM_TEST_PREVIEW_DIR'):
            from pathlib import Path
            QTest.qWait(250)
            self.view.grab().save(str(Path(os.environ['MFM_TEST_PREVIEW_DIR'])/'taxonomy-compact.png'))

    def test_tag_manager_aliases_merge_after_confirmation_and_can_clear(self):
        cid=self.db.get_or_create_category('Hub category')
        main=self.db.get_or_create_tag('Hub main',cid)
        source=self.db.get_or_create_tag('Hub source')
        self.addCleanup(self.db.delete_category,cid)
        self.addCleanup(self.db.delete_tag,main);self.addCleanup(self.db.delete_tag,source)
        self.db.add_tags_to_medias([self.single],[main],auto=True)
        self.db.add_tags_to_medias([self.single,self.members[0]],[source])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{main}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('#tag-search')")
        self.js("const input=document.querySelector('#tag-search');input.value='Hub';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.js(f"document.querySelector('[data-select-tag=\"{main}\"]').click();document.querySelector('[data-tag-action=aliases]').click();")
        self.wait_js("document.querySelector('#manage-tag-aliases')")
        self.js("document.querySelector('#modal-cancel').click();")
        self.assertIsNotNone(self.db.get_tag(source))
        self.js("document.querySelector('[data-tag-action=aliases]').click();const input=document.querySelector('#manage-tag-aliases');input.value='Hub source\\nHub alternate';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.assertIn('Hub source',self.js("return document.querySelector('#manage-alias-preview').textContent;"))
        self.assertIsNotNone(self.db.get_tag(source))
        self.assertIsNone(self.db._find_tag_alias('Hub alternate'))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open && document.querySelectorAll('[data-tag-row]').length===1")
        self.assertIsNone(self.db.get_tag(source))
        self.assertIn(main,self.db.get_tag_ids_for_media(self.members[0]))
        self.assertEqual(dict(self.db.annotation_snapshot([self.single])[self.single]['tags'])[main],0)
        self.assertIn(main,self.db.get_tag_ids_for_media(self.gid))
        self.assertIn('Hub alternate',self.js(f"return document.querySelector('[data-edit-tag=\"{main}\"]').title;"))
        self.js("const input=document.querySelector('#tag-search');input.value='Hub alternate';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.assertEqual(self.js("return document.querySelectorAll('[data-tag-row]').length;"),1)
        self.js("document.querySelector('[data-tag-action=aliases]').click();const input=document.querySelector('#manage-tag-aliases');input.value='';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open && document.querySelectorAll('[data-tag-row]').length===0")
        self.assertIsNone(self.db._find_tag_alias('Hub alternate'))
        self.assertIn(main,self.db.get_tag_ids_for_media(self.members[0]))

    def test_new_tag_in_manager_can_define_aliases_and_cancel_without_writes(self):
        source=self.db.get_or_create_tag('New hub source')
        self.db.add_tags_to_medias([self.single],[source])
        def cleanup():
            for tag in self.db.web_taxonomy()[0]:
                if tag['name'] in ('New hub source','New hub <main>'):self.db.delete_tag(tag['id'])
            for category in self.db.list_categories():
                if category['name']=='New hub category':self.db.delete_category(category['id'])
        self.addCleanup(cleanup)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{source}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('[data-tag-action=new-tag]')")
        fill="const name=document.querySelector('#manage-name');name.value='New hub <main>';name.dispatchEvent(new InputEvent('input',{bubbles:true}));const category=document.querySelector('#manage-category');category.value='New hub category';category.dispatchEvent(new InputEvent('input',{bubbles:true}));const aliases=document.querySelector('#manage-tag-aliases');aliases.value='New hub source';aliases.dispatchEvent(new InputEvent('input',{bubbles:true}));"
        self.js("document.querySelector('[data-tag-action=new-tag]').click();"+fill)
        self.assertIn('New hub source',self.js("return document.querySelector('#manage-alias-preview').textContent;"))
        self.assertNotIn('New hub category',[c['name'] for c in self.db.list_categories()])
        self.js("document.querySelector('#modal-cancel').click();")
        self.answer_dialog()
        self.wait_js("!document.querySelector('#modal').open")
        self.assertIsNotNone(self.db.get_tag(source))
        self.assertNotIn('New hub category',[c['name'] for c in self.db.list_categories()])
        self.js("document.querySelector('[data-tag-action=new-tag]').click();"+fill+"document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open && document.querySelector('#category-tree').textContent.includes('New hub category')")
        main=self.db.find_tag('New hub source',None)
        self.assertEqual(main['name'],'New hub <main>')
        self.assertIsNone(self.db.get_tag(source))
        self.assertIn(main['id'],self.db.get_tag_ids_for_media(self.single))

    def test_tag_manager_delete_includes_aliases_and_waits_for_confirmation(self):
        main=self.db.get_or_create_tag('Delete hub main')
        self.addCleanup(self.db.delete_tag,main)
        self.db.save_editor([dict(id=self.single,tags=[main])],[dict(id=main,aliases=['Delete hub alias'])])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{main}\"]')")
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('#tag-search')")
        self.js("const input=document.querySelector('#tag-search');input.value='Delete hub';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-tag-action=delete]').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertIn('同类名称规则',self.js("return document.querySelector('#modal-body').textContent;"))
        self.assertIsNotNone(self.db.get_tag(main))
        self.js("document.querySelector('#modal-cancel').click();")
        self.assertIsNotNone(self.db.get_tag(main))
        self.js("document.querySelector('[data-tag-action=delete]').click();document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open && document.querySelectorAll('[data-tag-row]').length===0")
        self.assertIsNone(self.db.get_tag(main))
        self.assertIsNone(self.db._find_tag_alias('Delete hub alias'))
        self.assertNotIn(main,self.db.get_tag_ids_for_media(self.single))
        self.assertIsNotNone(self.db.get_media(self.single))

    def test_compact_author_management_and_separate_editor_tag_settings(self):
        self.js("document.querySelector('[data-route=manage]').click();")
        self.wait_js("document.querySelector('[data-category=authors]')")
        self.js("document.querySelector('[data-category=authors]').click();")
        self.wait_js("document.querySelector('.compact-author-row')")
        self.js("document.querySelector('[data-tag-action=edit-author]').click();")
        self.wait_js("document.querySelector('#inline-author-name')")
        self.js("document.querySelector('[data-tag-action=save-author]').click();")
        self.wait_js("!document.querySelector('#inline-author-name')")
        self.js("document.querySelector('[data-route=library]').click();")
        self.wait_js("document.querySelectorAll('.media-card').length===5")
        self.open_editor()
        self.assertEqual(self.js("return document.querySelectorAll('#editor-tags [data-editor]').length;"),0)
        self.assertTrue(self.js("return !!document.querySelector('.editor-tag-settings [data-editor=tag-aliases]') && !!document.querySelector('#editor-setting-tag');"))
        self.assertTrue(self.js("return document.querySelector('link[rel=icon]').href.endsWith('/app-icon.svg') && document.querySelector('.brand img').src.endsWith('/app-icon.svg');"))

    def test_author_aliases_are_reviewed_then_reused_in_media_editor(self):
        main=self.db.add_author('Canonical UI alias fixture')
        other=self.db.add_author('Other platform UI alias fixture')
        self.addCleanup(self.db.delete_author,main);self.addCleanup(self.db.delete_author,other)
        self.db.add_authors_to_medias([self.members[3]],[other])
        self.js(f"location.hash='#edit?author={main}';")
        self.wait_js("document.querySelector('[data-field=aliases]')")
        self.js("const input=document.querySelector('[data-field=aliases]');input.value='Other platform UI alias fixture';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open && document.querySelector('.edit-diff')")
        self.assertIsNotNone(self.db.get_author(other))
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('发布者别名');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && !document.querySelector('#modal').open")
        self.assertIsNone(self.db.get_author(other))
        self.assertIn(main,self.db.get_author_ids_for_media(self.members[3]))
        self.open_editor()
        self.js("const input=document.querySelector('#editor-author-query');input.value='Other platform UI alias fixture';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.assertEqual(self.js("return document.querySelectorAll('#editor-authors [data-pick-author]').length;"),1)
        self.assertEqual(self.js("return document.querySelector('#editor-authors [data-pick-author]').textContent;"),'Canonical UI alias fixture')

    def test_comments_controls_and_display_are_removed(self):
        context=dict(site='x',url='https://x.com/fixture/status/123456',comments=[dict(id='987654',parent_id='123456',name='Reader',handle='reader',text='Legacy hidden reply',likes=42)])
        self.db.save_editor([dict(id=self.single,source_context=context)])
        self.addCleanup(self.db.save_editor,[dict(id=self.single,source_context={})])
        self.js(f"document.querySelector('[data-open=\"{self.single}\"]').click();")
        self.wait_js("document.querySelector('#detail').open")
        self.assertFalse(self.js("return !!document.querySelector('#detail .x-post-context');"))
        self.assertFalse(self.js("return document.querySelector('#detail').textContent.includes('Legacy hidden reply');"))
        self.js("document.querySelector('[data-action=detail-close]').click();")
        self.open_editor()
        self.assertFalse(self.js("return !!document.querySelector('#editor-page .x-post-context');"))
        self.js("document.querySelector('[data-editor=cancel]').click();")
        self.wait_js("!location.hash.startsWith('#edit')")
        self.js("document.querySelector('[data-route=settings]').click();")
        self.wait_js("document.querySelector('.floating-settings')")
        self.assertFalse(self.js("return !!document.querySelector('#x-capture-comments');"))
        self.assertFalse(self.js("return document.querySelector('.floating-settings').textContent.includes('高赞评论');"))
        self.assertFalse(self.js("return !!document.querySelector('[data-floating-action]');"))

    def test_capture_shortcut_record_type_save_and_reload(self):
        from src import settings
        old = settings.get('capture_shortcut')
        self.addCleanup(settings.set, 'capture_shortcut', old)
        self.js("document.querySelector('[data-route=settings]').click();")
        self.wait_js("document.querySelector('#capture-shortcut')")
        self.assertEqual(self.js("return document.querySelector('#capture-shortcut').value"), old)
        self.js("document.querySelector('.floating-settings').scrollIntoView({block:'center'})")
        self.layout_guide_shot('floating-1','.floating-settings')
        self.js("document.querySelector('#floating-enabled').focus()")
        self.layout_guide_shot('floating-2','.floating-settings header')
        self.js("document.querySelector('.floating-settings header .help-tip').focus()")

        self.js("document.querySelector('.extension-guide').open=true;document.querySelector('.extension-guide summary').focus();document.querySelector('.floating-settings').scrollIntoView({block:'center'})")

        self.js("document.querySelector('.extension-guide').open=false;document.querySelector('#record-shortcut').focus();document.querySelector('#record-shortcut').click()")
        self.layout_guide_shot('captureShortcut-1','.floating-settings')
        def key(key, **modifiers):
            self.js(f"document.querySelector('#record-shortcut').dispatchEvent(new KeyboardEvent('keydown', {json.dumps(dict(key=key,bubbles=True,cancelable=True,**modifiers))}))")
        key('Alt',altKey=True)
        self.assertTrue(self.js("return document.querySelector('#record-shortcut').getAttribute('aria-pressed')==='true'"))
        key('K',ctrlKey=True,altKey=True)
        key('P',shiftKey=True)
        self.assertEqual(self.js("return document.querySelector('#capture-shortcut').value"),'Ctrl+Alt+K')
        self.js("document.querySelector('#shortcut-form [type=submit]').click()")
        self.wait_js("document.querySelector('#shortcut-status').textContent.includes('已保存快捷键 Ctrl+Alt+K')")
        self.assertEqual(settings.get('capture_shortcut'),'Ctrl+Alt+K')
        self.layout_guide_shot('captureShortcut-2','.floating-settings')
        self.js("""const field=document.querySelector('#capture-shortcut');field.focus();
            field.dispatchEvent(new KeyboardEvent('keydown',{key:'G',altKey:true,shiftKey:true,bubbles:true}));
            field.dispatchEvent(new KeyboardEvent('keydown',{key:'D',ctrlKey:true,bubbles:true}));""")
        self.assertEqual(self.js("return document.querySelector('#capture-shortcut').value"), 'Shift+Alt+G')
        self.js("document.querySelector('#capture-shortcut').value='Ctrl+Alt';document.querySelector('#shortcut-form').requestSubmit()")
        self.wait_js("document.querySelector('#shortcut-status').textContent.includes('请输入')")
        self.assertEqual(settings.get('capture_shortcut'),'Ctrl+Alt+K')
        self.js("document.querySelector('#capture-shortcut').value=' alt + shift + b ';document.querySelector('#shortcut-form').requestSubmit()")
        self.wait_js("document.querySelector('#capture-shortcut').value==='Shift+Alt+B'")
        self.page.triggerAction(QWebEnginePage.WebAction.Reload)
        self.wait_js("document.querySelector('#capture-shortcut')?.value==='Shift+Alt+B'")

    def test_capture_shortcut_on_work_page(self):
        from pathlib import Path
        from src.floating import FloatingBall
        extension = Path(__file__).resolve().parents[1] / 'app' / 'extension'
        scripts = '\n'.join((extension / name).read_text(encoding='utf8') for name in ('shortcut-keys.js','capture-shortcut.js'))
        from PySide6.QtTest import QSignalSpy
        loaded = QSignalSpy(self.page.loadFinished)
        self.page.setHtml("""<meta charset=utf-8><style>body{margin:32px;background:#edf2ef;color:#29433d;font:18px sans-serif}
            main{width:360px;background:white;padding:24px}h2{margin-top:0}input{padding:6px}</style>
            <main><h2>海岸晨光</h2><svg viewBox="0 0 360 140" aria-label="合成插画">
            <rect width="360" height="140" fill="#dbeae6"/><circle cx="240" cy="46" r="26" fill="#f5c388"/>
            <path fill="#7ea69b" d="M0 90L78 60 166 87 270 72 360 94V140H0Z"/>
            <path fill="#416f73" d="M0 102Q100 90 210 107T360 100V140H0Z"/></svg>
            <p>单图作品 · 操作示例</p><input aria-label="搜索" placeholder="搜索作品"></main>
            <script>window.sent=0;window.chrome={runtime:{id:'fixture',sendMessage:async()=>{sent++}},
              storage:{local:{get:async()=>({})},onChanged:{addListener:fn=>window.changeShortcut=fn}}};
            </script><script>""" + scripts + "</script>")
        self.assertTrue(loaded.wait(6000))
        self.wait_js("typeof window.changeShortcut==='function'")
        self.view.activateWindow()
        self.view.setFocus()
        target = self.view.focusProxy()
        combo = Qt.AltModifier | Qt.ShiftModifier
        QTest.keyClick(target, Qt.Key_C, combo)
        self.wait_js("window.sent===1")
        from PySide6.QtGui import QKeyEvent
        APP.sendEvent(target, QKeyEvent(QEvent.KeyPress, Qt.Key_C, combo, 'C', True))
        self.js("document.body.dispatchEvent(new KeyboardEvent('keydown',{key:'C',altKey:true,shiftKey:true,bubbles:true}))")
        self.assertEqual(self.js("return sent"),1)
        self.js("document.querySelector('input').focus()")
        QTest.keyClick(target, Qt.Key_C, combo)
        self.js("document.activeElement.blur();changeShortcut({capture_shortcut:{newValue:'Ctrl+Alt+K'}},'local')")
        QTest.keyClick(target, Qt.Key_C, combo)
        self.assertEqual(self.js("return sent"),1)
        QTest.keyClick(target, Qt.Key_K, Qt.ControlModifier | Qt.AltModifier)
        self.wait_js("window.sent===2")
        if directory := os.environ.get('MFM_LAYOUT_GUIDE_DIR'):
            import io
            from PySide6.QtCore import QBuffer, QIODevice
            self.js("document.querySelector('input').value=''")
            ball = FloatingBall(self.service, self.url)
            try:
                self.view.move(5,5)
                ball.move(self.view.mapToGlobal(QPoint(365,100)))
                ball.show()
                QTest.qWait(250)
                origin=self.view.mapToGlobal(QPoint(24,24))
                shot=ball.screen().grabWindow(0,origin.x(),origin.y(),430,267)
                self.assertTrue(shot.save(str(Path(directory)/'floating-3.webp'),'WEBP',95))
            finally:
                ball.close()
            # Use the same synthetic illustration in the review screenshot.
            rect=self.js("const r=document.querySelector('svg').getBoundingClientRect();return [r.x,r.y,r.width,r.height]")
            media=QBuffer()
            media.open(QIODevice.WriteOnly)
            self.assertTrue(self.view.grab().copy(*map(int,rect)).save(media,'PNG'))
            content=bytes(media.data())
            uid=self.service.capture_prepare(dict(source_url='https://www.pixiv.net/artworks/987',
                image_url='https://i.pximg.net/img-original/987_p0.png', title='海岸晨光', page_count=1,
                tags=[], author={'id':'123','name':'插画示例'}))['upload_id']
            self.addCleanup(self.service.release_upload,uid)
            self.service.upload_file(uid,'987_p0.png',io.BytesIO(content),len(content))
            self.service.capture_finish(uid)
            self.page.setUrl(QUrl(self.url+'#edit?upload='+uid))
            self.wait_js("document.querySelector('.editor-preview img')?.naturalWidth>0")
            self.layout_guide_shot('floating-4')

    def test_legacy_comments_are_not_shown_when_reading_a_group(self):
        context=dict(site='x',url='https://x.com/fixture/status/123456',comments=[dict(id='987654',parent_id='123456',name='Reader',handle='reader',text='Legacy group reply',likes=42)])
        self.db.save_editor([dict(id=self.gid,source_context=context)])
        self.addCleanup(self.db.save_editor,[dict(id=self.gid,source_context={})])
        self.js(f"document.querySelector('.media-card[data-id=\"{self.gid}\"] .card-preview').click();")
        self.wait_js("document.querySelector('#group-browser').open")
        self.assertFalse(self.js("return !!document.querySelector('#group-browser .x-post-context');"))
        self.assertFalse(self.js("return document.querySelector('#group-browser').textContent.includes('Legacy group reply');"))


    def test_editor_drag_classification_is_deferred_until_save(self):
        self.open_editor()
        tag=self.tags[1]
        self.assertFalse(self.js("return !!document.querySelector('[data-editor=move-selected]')"))
        self.assertIn('拖动标签边缘',self.js("return document.querySelector('.editor-options h3 + p').textContent"))
        self.drag_editor_tag(f'#editor-tags [data-pick-tag="t{tag}"]', '[data-drop-category=""]')
        self.assertEqual(self.db.get_tag(tag)['category_id'],self.category)
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('标签分类');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertIsNone(self.db.get_tag(tag)['category_id'])

    def drag_editor_tag(self, source, target, *, shift=False):
        return self.js(f"""
            const dataTransfer=new DataTransfer(), options={{bubbles:true,cancelable:true,dataTransfer,shiftKey:{json.dumps(shift)}}};
            const source=document.querySelector({json.dumps(source)}), target=document.querySelector({json.dumps(target)});
            source.dispatchEvent(new DragEvent('dragstart',options));
            const allowed=!target.dispatchEvent(new DragEvent('dragover',options));
            if(allowed)target.dispatchEvent(new DragEvent('drop',options));
            source.dispatchEvent(new DragEvent('dragend',options));
            return allowed;
        """)

    def test_editor_shift_drag_selected_tags_in_import_draft(self):
        self.stage_import_choice(captured=False)
        names=['Shift draft one','Shift draft two']
        self.js(f"for(const name of {json.dumps(names)}){{document.querySelector('#editor-new-tag').value=name;document.querySelector('[data-editor=new-tag]').click()}}")
        self.js("document.querySelector('#editor-new-category').value='all'")
        first='#editor-current-tags [data-pick-tag]'
        self.assertTrue(self.drag_editor_tag(first, '#editor-new-category', shift=True))
        self.js("document.querySelector('[data-drop-category=all]').click()")
        self.assertEqual(self.js("return [...document.querySelectorAll('#editor-tags .editor-tag-name')].map(n=>n.textContent)"),names)
        self.assertTrue(self.drag_editor_tag(first, '[data-drop-category=""]'))
        self.assertEqual(self.js("return [...document.querySelectorAll('#editor-tags .editor-tag-name')].map(n=>n.textContent)"),names[1:])
        self.js("document.querySelector('[data-editor=cancel]').click()")
        self.answer_dialog()
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertFalse(any(t['name'] in names for t in self.db.web_taxonomy()[0]))
        self.assertNotIn('all',[c['name'] for c in self.db.list_categories()])

    def editor_tag_search(self, text):
        self.js(f"const input=document.querySelector('#editor-tag-query');input.value={json.dumps(text)};input.dispatchEvent(new InputEvent('input',{{bubbles:true}}));")

    def test_editor_tag_settings_scrolls_all_matches_in_the_selected_category(self):
        tag = self.db.save_web_tag('Zebra label', aliases=['Stadtstraße'])
        self.addCleanup(self.db.delete_tag, tag)
        same_name = self.db.get_or_create_tag('Tag 144')
        self.addCleanup(self.db.delete_tag, same_name)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tag}\"]')")
        self.open_editor()
        self.js("document.querySelector('.editor-tag-settings').open=true")
        def open_picker():
            self.js("document.querySelector('#editor-setting-tag + .select-control button').click()")
            self.wait_js("document.activeElement.matches('.select-popup input')")
        def options():
            return self.js("return [...document.querySelectorAll('.select-popup [role=option]')].map(o=>[o.textContent,o.title])")
        def selected():
            return self.js("return document.querySelector('#editor-setting-tag').value")
        def key(keycode):
            QTest.keyClick(self.view.focusProxy(),keycode)

        # The upper search spans candidate pages. The popup can narrow those results further.
        self.editor_tag_search('Tag 0')
        open_picker()
        self.wait_js("document.querySelector('.select-popup [role=option]')?.getAttribute('aria-setsize')==='100'")
        self.assertLess(len(options()),60)
        key(Qt.Key.Key_PageDown)
        self.wait_js("document.querySelector('.select-popup [role=listbox]').scrollTop>0")
        key(Qt.Key.Key_End)
        self.wait_js("document.querySelector('.select-popup .focused')?.textContent==='Tag 099'")
        QTest.keyClicks(self.view.focusProxy(),'144')
        self.wait_js("document.querySelector('.select-popup [role=listbox]').textContent==='没有匹配项'")
        key(Qt.Key.Key_Escape)
        self.editor_tag_search('STADTSTRASSE')
        open_picker()
        self.assertEqual([name for name,_ in options()], ['Zebra label'])
        key(Qt.Key.Key_Return)
        self.wait_js(f"document.querySelector('#editor-setting-tag').value==='t{tag}'")
        self.editor_tag_search('no such candidate')
        self.assertEqual(selected(),'')
        self.assertTrue(self.js("return [...document.querySelectorAll('.editor-tag-settings [data-editor]')].every(b=>b.disabled)"))
        open_picker()
        self.assertEqual(options(),[])
        key(Qt.Key.Key_Escape)

        # The same name may be offered by two categories. The dropdown searches within the upper scope.
        self.editor_tag_search('Tag 144')
        open_picker()
        self.assertCountEqual(options(),[['Tag 144','Many tags'],['Tag 144','未分类']])
        key(Qt.Key.Key_Escape)
        self.js("""document.querySelector('[data-drop-category="Many tags"]').click()""")
        open_picker()
        self.assertEqual(options(),[['Tag 144','Many tags']])
        self.pointer_click('.select-popup [role=option]')
        self.assertEqual(selected(),f't{self.tags[144]}')
        self.editor_tag_search('  ')
        open_picker()
        self.wait_js("document.querySelector('.select-popup [role=option]')?.getAttribute('aria-setsize')==='145'")
        self.assertEqual(self.js("return document.querySelector('.select-popup .focused').textContent"),'Tag 144')
        key(Qt.Key.Key_Escape)
        self.js("document.querySelector('[data-category-filter]:not([data-drop-category])').click()")
        self.assertEqual(selected(),f't{self.tags[144]}')
        open_picker()
        self.assertGreaterEqual(self.js("return Number(document.querySelector('.select-popup [role=option]').getAttribute('aria-setsize'))"),147)
        QTest.keyClicks(self.view.focusProxy(),'STADTSTRASSE')
        self.assertEqual([name for name,_ in options()],['Zebra label'])
        key(Qt.Key.Key_Return)
        self.wait_js(f"document.querySelector('#editor-setting-tag').value==='t{tag}'")
        self.js("document.querySelector('[data-editor=tag-aliases]').click()")
        self.wait_js("document.querySelector('#editor-tag-aliases')?.value.includes('Stadtstraße')")
        self.js("""document.querySelector('#modal-cancel').click();document.querySelector('[data-drop-category=""]').click()""")
        open_picker()
        self.assertTrue(all(category=='未分类' for _,category in options()))
        QTest.keyClicks(self.view.focusProxy(),'Tag 144')
        key(Qt.Key.Key_Return)
        self.wait_js(f"document.querySelector('#editor-setting-tag').value==='t{same_name}'")

    def test_editor_tag_rename_stages_rejects_conflicts_and_preserves_links(self):
        category=self.db.save_web_category("主题",color="#98c8ad")
        self.addCleanup(self.db.delete_category,category)
        tag=self.db.save_web_tag("自然",category_name="主题",aliases=["山野"])
        for tid in [tag,*(self.db.get_or_create_tag(n,category) for n in ("自然风光","旅行","人文"))]:
            self.addCleanup(self.db.delete_tag,tid)
        occupied=self.db.find_tag('自然风光',category)['id']
        self.db.add_tags_to_medias([self.single,self.members[0]],[tag,occupied])
        original={mid:self.db.get_tag_ids_for_media(mid) for mid in (self.single,self.members[0])}
        self.js("document.querySelector('#refresh').click()")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tag}\"]')")
        self.capture_editor_guide('tag-rename','MFM_TAG_RENAME_GUIDE_DIR')
        def click(selector):
            self.js(f"document.querySelector({json.dumps(selector)}).click()")
        def rename(name):
            self.js(f"document.querySelector('#editor-rename-tag').value={json.dumps(name)}")
            click('#modal-submit')
        for save in (False,True):
            self.open_editor()
            self.editor_tag_search('山野')
            click('.editor-tag-settings summary')
            click('[data-editor=tag-rename]')
            self.wait_js("document.querySelector('#editor-rename-tag')?.value==='自然'")
            rename('自然风光')
            self.wait_js("document.querySelector('#modal-error').textContent.includes('占用')")
            self.assertTrue(self.js(f"return !!document.querySelector('#editor-current-tags [data-pick-tag=t{occupied}]')"))
            rename('自然观察')
            self.wait_js("!document.querySelector('#modal').open && document.querySelector('#editor-setting-tag + .select-control .select-value').textContent==='自然观察'")
            self.assertTrue(self.js(f"return document.querySelector('#editor-current-tags [data-pick-tag=t{tag}]').textContent.includes('自然观察')"))
            self.assertEqual(self.db.get_tag(tag)['name'],'自然')
            if save:
                click('#editor-save')
                self.wait_js("document.querySelector('.edit-diff')?.textContent.includes('自然观察')")
                click('#modal-submit')
            else:
                click('[data-editor=cancel]')
                self.answer_dialog()
            self.wait_js("!location.hash.startsWith('#edit')")
            self.assertEqual(self.db.get_tag(tag)['name'],'自然观察' if save else '自然')
        self.assertEqual(set(self.db.tag_editor_state(tag)['aliases']),{'山野','自然'})
        self.assertTrue(all(self.db.get_tag_ids_for_media(mid)==ids for mid,ids in original.items()))
        click('[data-route=manage]')
        self.wait_js("!!document.querySelector('#tag-search')")
        self.js("const n=document.querySelector('#tag-search');n.value='自然观察';n.dispatchEvent(new Event('input'))")
        click(f'[data-tag-action=edit][data-id="{tag}"]')
        self.js("document.querySelector('#inline-tag-name').value='山野观察'")
        click('[data-tag-action=inline-save]')
        self.assertEqual(self.db.get_tag(tag)['name'],'自然观察')
        click('#modal-submit')
        self.wait_js("!document.querySelector('#modal').open")
        self.assertEqual(self.db.get_tag(tag)['name'],'山野观察')
        self.assertTrue(all(self.db.get_tag_ids_for_media(mid)==ids for mid,ids in original.items()))

    def test_editor_shared_tag_delete_requires_confirmation_and_save(self):
        tag=self.db.get_or_create_tag('Delete UI fixture')
        self.db.add_tags_to_medias([self.single,self.members[0]],[tag])
        self.addCleanup(self.db.delete_tag,tag)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tag}\"]')")
        self.open_editor()
        self.editor_tag_search('Delete UI fixture')
        self.js("document.querySelector('[data-editor=tag-delete]').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('所有使用它的媒体');"))
        self.js("document.querySelector('#modal-cancel').click();")
        self.assertIsNotNone(self.db.get_tag(tag))
        self.assertTrue(self.js(f"return !!document.querySelector('[data-pick-tag=t{tag}]');"))
        self.js("document.querySelector('[data-editor=tag-delete]').click();document.querySelector('#modal-submit').click();")
        self.wait_js(f"!document.querySelector('#editor-tags [data-pick-tag=t{tag}]')")
        self.assertIsNotNone(self.db.get_tag(tag))
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal-body').textContent.includes('删除共享标签')")
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertIsNone(self.db.get_tag(tag))
        self.assertNotIn(tag,self.db.get_tag_ids_for_media(self.members[0]))
        self.assertIsNotNone(self.db.get_media(self.single))

    def test_editor_aliases_merge_globally_and_search_by_alias(self):
        main=self.db.get_or_create_tag('Alias UI main')
        source=self.db.get_or_create_tag('Alias UI source')
        self.addCleanup(self.db.delete_tag,main)
        self.addCleanup(self.db.delete_tag,source)
        self.db.add_tags_to_medias([self.single,self.members[1]],[source])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{main}\"]')")
        self.js(f"location.hash='#library?spec='+encodeURIComponent(JSON.stringify({{tag_ids:[{source}]}}));")
        self.wait_js("document.querySelectorAll('.media-card').length===2")
        self.open_editor()
        self.editor_tag_search('Alias UI main')
        self.js("document.querySelector('[data-editor=tag-aliases]').click();")
        self.wait_js("document.querySelector('#editor-tag-aliases')")
        self.js("const input=document.querySelector('#editor-tag-aliases');input.value='Alias UI source';input.dispatchEvent(new InputEvent('input',{bubbles:true}));")
        self.assertTrue(self.js("return document.querySelector('#editor-alias-preview').textContent.includes('Alias UI source');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.assertIsNotNone(self.db.get_tag(source))
        self.editor_tag_search('Alias UI source')
        self.assertEqual(self.js("return document.querySelectorAll('#editor-tags [data-pick-tag]').length;"),1)
        self.assertEqual(self.js("return document.querySelector('#editor-tags [data-pick-tag]').textContent;"),'Alias UI main')
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open && document.querySelector('.edit-diff')")
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('同类名称');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertIsNone(self.db.get_tag(source))
        self.assertIn(main,self.db.get_tag_ids_for_media(self.members[1]))
        self.assertEqual(self.db.find_tag('ALIAS UI SOURCE',None)['id'],main)
        self.assertEqual(self.js("return JSON.parse(new URLSearchParams(location.hash.split('?')[1]).get('spec')).tag_ids;"),[main])

    def test_editor_discarding_tag_changes_keeps_database(self):
        tag=self.db.get_or_create_tag('Discard UI tag')
        self.addCleanup(self.db.delete_tag,tag)
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{tag}\"]')")
        self.open_editor()
        self.editor_tag_search('Discard UI tag')
        self.js("document.querySelector('[data-editor=tag-delete]').click();document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.js("document.querySelector('[data-editor=cancel]').click();")
        self.answer_dialog()
        self.wait_js("!location.hash.startsWith('#edit')")
        self.assertIsNotNone(self.db.get_tag(tag))

    def test_editor_new_tag_can_be_canonical_before_first_save(self):
        source=self.db.get_or_create_tag('New alias UI source')
        self.addCleanup(self.db.delete_tag,source)
        self.db.add_tags_to_medias([self.members[2]],[source])
        self.js("document.querySelector('#refresh').click();")
        self.wait_js(f"document.querySelector('#filter-tags option[value=\"{source}\"]')")
        self.open_editor()
        self.js("document.querySelector('#editor-new-tag').value='New alias UI main';document.querySelector('[data-editor=new-tag]').click();")
        self.editor_tag_search('New alias UI main')
        self.js("document.querySelector('[data-editor=tag-aliases]').click();")
        self.wait_js("document.querySelector('#editor-tag-aliases')")
        self.js("document.querySelector('#editor-tag-aliases').value='New alias UI source';document.querySelector('#modal-submit').click();")
        self.wait_js("!document.querySelector('#modal').open")
        self.assertIsNotNone(self.db.get_tag(source))
        self.js("document.querySelector('#editor-new-tag').value='NEW ALIAS UI SOURCE';document.querySelector('#editor-new-category').value='Many tags';document.querySelector('[data-editor=new-tag]').click()")
        status=self.js("return document.querySelector('#editor-tag-status').textContent")
        self.assertIn('New alias UI main',status)
        self.assertIn('已在当前标签中',status)
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('.edit-diff')")
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('同类名称：New alias UI main');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit')")
        main=self.db.find_tag('New alias UI source',None)
        self.assertEqual(main['name'],'New alias UI main')
        self.addCleanup(self.db.delete_tag,main['id'])
        self.assertIn(main['id'],self.db.get_tag_ids_for_media(self.members[2]))
        self.assertIn(main['id'],self.db.get_tag_ids_for_media(self.single))
        self.assertIsNone(self.db.get_tag(source))

    def test_editor_declining_leave_keeps_draft_and_database(self):
        self.open_editor()
        old=self.db.get_media(self.single)['description']
        self.js("const input=document.querySelector('[data-field=description]');input.value='Draft only';input.dispatchEvent(new InputEvent('input',{bubbles:true}));document.querySelector('[data-route=authors]').click();")
        self.assertTrue(self.js("return location.hash.startsWith('#edit') && document.querySelector('[data-field=description]').value==='Draft only';"))
        self.assertEqual(self.db.get_media(self.single)['description'],old)


    def test_pixiv_adapter_reads_original_names_and_caption_links(self):
        from pathlib import Path
        script=(Path(__file__).resolve().parents[1]/'app/extension/pixiv.js').read_text(encoding='utf-8')
        script=script.replace('export async function','async function').replace('location.pathname',"'/artworks/123'").replace('location.hostname',"'www.pixiv.net'")
        body=dict(illustType=0,pageCount=1,urls={'original':'https://i.pximg.net/img-original/123_p0.png'},illustTitle='Synthetic title',
                  illustComment='<p>Caption<br>Second line</p><a href="https://example.com/art">Portfolio</a>',
                  tags={'tags':[{'tag':'原始名称','translation':{'en':'translated'}}]},userId='456',userName='Fixture author',width=48,height=64)
        payload=json.dumps(body,ensure_ascii=False)
        self.js("window.fixtureFetch=window.fetch;window.fetch=async path=>({ok:true,json:async()=>({error:false,body:path.includes('/user/')?{imageBig:'https://i.pximg.net/avatar.png'}:"+payload+"})});"+script+";window.pixivResult=null;readPixiv().then(r=>window.pixivResult=r).catch(e=>window.pixivResult={error:e.message}).finally(()=>window.fetch=window.fixtureFetch);")
        self.wait_js('window.pixivResult')
        result=self.js('return window.pixivResult;')
        self.assertNotIn('error',result,result)
        self.assertEqual(result['tags'],['原始名称'])
        self.assertEqual(result['title'],'Synthetic title')
        self.assertEqual(result['author']['avatar_url'],'https://i.pximg.net/avatar.png')
        self.assertIn('Caption\nSecond line'.replace('\\n','\n'),result['description'])
        self.assertIn('https://example.com/art',result['description'])

    def test_editor_responsive_layout_and_synthetic_previews(self):
        self.open_editor()
        self.wait_js("document.querySelector('.editor-preview img').naturalWidth===80")
        self.assertTrue(self.js("return !document.querySelector('.sidebar').getClientRects().length && getComputedStyle(document.querySelector('.workspace')).marginLeft==='0px' && !!document.querySelector('.editor-sidebar').getClientRects().length"))
        output=os.environ.get('MFM_TEST_PREVIEW_DIR')
        QTest.qWait(250)
        if output:
            from pathlib import Path
            Path(output).mkdir(parents=True,exist_ok=True)
            self.view.grab().save(str(Path(output)/'media-editor-light.png'))
        self.js("document.body.classList.add('dark');")
        QTest.qWait(250)
        if output:self.view.grab().save(str(Path(output)/'media-editor-dark.png'))
        self.view.resize(520,850);QTest.qWait(100)
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=document.documentElement.clientWidth+2;"))


    def test_staged_video_recovers_from_failed_first_request_and_plays_after_save(self):
        from io import BytesIO
        import subprocess
        from hashlib import sha256
        from src.web.server import Handler

        ffmpeg = paths.find_tool('ffmpeg')
        if not ffmpeg:
            self.skipTest('Video fixture needs ffmpeg')
        video = self.service.root / 'preview-retry.webm'
        subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=80x60:r=12:d=3',
                        '-c:v', 'libvpx', str(video)], check=True, timeout=20)
        content = video.read_bytes()
        digest = sha256(content).hexdigest()
        uid = self.service.upload_start()['upload_id']
        self.addCleanup(self.service.release_upload, uid)
        self.service.upload_file(uid, video.name, BytesIO(content), len(content))
        failures = []
        send_file = Handler.file

        def interrupt_first_preview(handler, target, *args, **kwargs):
            if handler.path.startswith(f'/staged/{uid}/') and handler.command == 'GET' and not failures:
                failures.append(handler.path)
                return handler.json({'error': '临时预览连接中断'}, 503)
            return send_file(handler, target, *args, **kwargs)

        player = "document.querySelector('.editor-preview video')"
        with patch.object(Handler, 'file', interrupt_first_preview):
            self.js(f"location.hash='#edit?upload={uid}';")
            self.wait_js(f"{player}?.duration===3")
        self.assertEqual(len(failures), 1)
        self.js(f"{player}.muted=true;{player}.play().catch(()=>{{}})")
        self.wait_js(f"{player}.currentTime>0")
        try:
            self.js("document.querySelector('#editor-save').click();")
            self.wait_js("document.querySelector('#modal').open")
            self.js("document.querySelector('#modal-submit').click();")
            self.wait_js("document.body.dataset.page==='library' && !location.hash.startsWith('#edit')")
            row = self.db.get_media_by_sha256(digest)
            self.assertIsNotNone(row)
            self.assertEqual(paths.from_rel(row['rel_path']).read_bytes(), content)
            self.js(f"location.hash='#library?item={row['id']}';")
            library_player = "document.querySelector('.detail-preview video')"
            self.wait_js(f"{library_player}?.duration===3")
            self.js(f"{library_player}.muted=true;{library_player}.play().catch(()=>{{}})")
            self.wait_js(f"{library_player}.currentTime>0")
        finally:
            if row := self.db.get_media_by_sha256(digest):
                self.db.delete_media(row['id'])

    def test_staged_video_manual_retry_keeps_draft(self):
        from io import BytesIO
        import subprocess
        from src.web.server import Handler

        ffmpeg = paths.find_tool('ffmpeg')
        if not ffmpeg:
            self.skipTest('Video fixture needs ffmpeg')
        video = self.service.root / '预览示例.webm'
        subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'smptebars=s=480x270:r=12:d=3',
                        '-c:v', 'libvpx', str(video)], check=True, timeout=20)
        content = video.read_bytes()
        uid = self.service.upload_start()['upload_id']
        self.addCleanup(self.service.release_upload, uid)
        self.service.upload_file(uid, video.name, BytesIO(content), len(content))
        available = threading.Event()
        send_file = Handler.file

        def staged_video_response(handler, target, *args, **kwargs):
            if handler.path.startswith(f'/staged/{uid}/') and not available.is_set():
                return handler.json({'error': '预览连接暂时不可用'}, 503)
            return send_file(handler, target, *args, **kwargs)

        retry = '.editor-preview .import-video-retry'
        player = "document.querySelector('.editor-preview video')"
        with patch.object(Handler, 'file', staged_video_response):
            self.js(f"location.hash='#edit?upload={uid}';")
            self.wait_js("document.querySelector('#toast.error')?.textContent.includes('预览连接暂时不可用')")
            self.assertEqual(self.js(f"return document.querySelector('{retry}').getAttribute('aria-label');"), '重试视频预览')
            self.js("const notes=document.querySelector('[data-field=notes]');"
                    "notes.value='预览重试前的草稿';notes.dispatchEvent(new Event('input',{bubbles:true}));")
            self.layout_guide_shot('retryImportVideo-1', '.editor-preview')
            self.view.resize(600, 800)
            self.wait_js("innerWidth===600")
            self.assertTrue(self.js(f"""const button=document.querySelector('{retry}').getBoundingClientRect();
                const video={player}.getBoundingClientRect();
                return Math.abs(button.left+button.width/2-video.left-video.width/2)<1 &&
                    button.top>=video.top && button.bottom<video.top+video.height*.7;"""))
            available.set()
            self.pointer_click(retry)
            self.wait_js(f"{player}.readyState>=2 && document.querySelector('{retry}').hidden")
            self.assertEqual(self.js("return document.querySelector('[data-field=notes]').value;"), '预览重试前的草稿')
            self.assertIn(uid, self.service.uploads)
            self.view.resize(1280, 800)
            self.wait_js("innerWidth===1280")
            self.layout_guide_shot('retryImportVideo-2', '.editor-preview')
            self.js(f"{player}.muted=true;{player}.play().catch(()=>{{}})")
            self.wait_js(f"{player}.currentTime>0")

    def test_staged_capture_opens_same_editor_and_saves_after_review(self):
        import io
        payload=dict(source_url='https://www.pixiv.net/artworks/987',image_url='https://i.pximg.net/img-original/987_p0.png',title='Capture fixture',description='Captured caption',page_count=1,illust_type=0,tags=['Capture UI tag'],author={'id':'998','name':'Capture UI author'})
        uid=self.service.capture_prepare(payload)['upload_id']
        buffer=io.BytesIO();Image.new('RGB',(30,42),(13,22,99)).save(buffer,'PNG');raw=buffer.getvalue()
        self.service.upload_file(uid,'987_p0.png',io.BytesIO(raw),len(raw))
        self.service.capture_finish(uid);self.service.post('/api/capture/ack',{'upload_id':uid})
        self.js(f"location.hash='#edit?upload={uid}';")
        self.wait_js("document.querySelector('.editor-preview img')?.naturalWidth===30")
        self.pointer_click('.editor-preview [data-lightbox]')
        self.wait_js("document.querySelector('#lightbox img')?.naturalWidth===30")
        self.assertIn(f'/staged/{uid}/', self.js("return document.querySelector('#lightbox img').src"))
        self.pointer_click('#lightbox-close')
        self.wait_js("!document.querySelector('#lightbox').open")
        self.assertEqual(self.js("return document.querySelector('[data-field=alias]').value;"),'Capture fixture')
        self.assertEqual(self.js("return document.querySelector('[data-field=description]').value;"),'Captured caption')
        self.assertFalse(any(t['name']=='Capture UI tag' for t in self.db.web_taxonomy()[0]))
        self.js("document.querySelector('#editor-save').click();")
        self.wait_js("document.querySelector('#modal').open")
        self.assertTrue(self.js("return document.querySelector('#modal-body').textContent.includes('未分类') && document.querySelector('#modal-body').textContent.includes('users/998');"))
        self.js("document.querySelector('#modal-submit').click();")
        self.wait_js("!location.hash.startsWith('#edit') && document.body.dataset.page!=='edit'")
        tag=next(t for t in self.db.web_taxonomy()[0] if t['name']=='Capture UI tag')
        self.assertIsNone(tag['category_id'])
        author=self.db.find_author('Capture UI author')
        mid=self.db.list_author_works(author['id'])[0]['id']
        self.addCleanup(self.db.delete_tag,tag['id'])
        self.addCleanup(self.db.delete_author,author['id'])
        self.addCleanup(self.db.delete_media,mid)
        self.assertEqual(self.db.get_media(mid)['description'],'Captured caption')


    def test_extension_setup_from_settings_and_chrome_connection_page(self):
        folder = paths.APP_DIR / 'extension'
        version = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))['version']
        self.js("document.querySelector('[data-route=settings]').click()")
        self.wait_js("document.querySelector('.extension-guide summary')")
        self.js("document.querySelector('.floating-settings').scrollIntoView({block:'center'})")
        self.layout_guide_shot('extension-1', '.floating-settings')
        for pairing in (False, True):
            if pairing:
                self.page.setUrl(QUrl(self.url+'connect-chrome'))
                self.wait_js("document.querySelector('.chrome-pairing .extension-guide summary')")
            self.js("""
                Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{window.copied=text}}});
                document.querySelector('.extension-guide summary').click();
            """)
            self.wait_js("document.querySelector('#extension-directory')?.textContent")
            self.assertEqual(self.js("return document.querySelector('.extension-version').textContent"), 'v'+version)
            self.js("document.querySelector('[data-copy=chrome-address]').click()")
            self.wait_js("window.copied==='chrome://extensions/'")
            self.js("document.querySelector('[data-copy=extension-directory]').click()")
            self.assertEqual(self.js("return window.copied"), str(folder))
            self.assertTrue(self.js("return !!document.querySelector('.extension-guide a[download][href=\"/extension.zip\"]')"))
            if os.environ.get('MFM_LAYOUT_GUIDE_DIR'):
                # Use an example installation path in the published instructions.
                self.js(r"""document.querySelector('#extension-directory').textContent='D:\\媒体管理器\\app\\extension';
                    document.querySelector('.extension-guide').scrollIntoView({block:'center'})""")
                if pairing:
                    self.layout_guide_shot('extensionFolder-2', '.chrome-pairing')
                else:
                    self.layout_guide_shot('extension-2', '.extension-guide')
            with patch('src.web.server.open_folder') as show:
                self.js("document.querySelector('[data-open-extension]').click()")
                self.wait_js("document.querySelector('#extension-state').textContent.includes('已打开')")
                show.assert_called_once_with(folder)
            if not pairing:
                self.layout_guide_shot('extensionFolder-1', '.extension-steps section:nth-child(2)')
                self.js("""document.querySelector('.extension-guide').open=false;
                    document.querySelector('.floating-settings').scrollIntoView({block:'center'});
                    window.postMessage({type:'mfm-extension-status',phase:'connected',version:"""+json.dumps(version)+"},location.origin)")
                self.wait_js("document.querySelector('#bridge-status').textContent.includes('已自动连接')")
                self.layout_guide_shot('extension-3', '.floating-settings')
            else:
                self.view.resize(390,820)
                self.wait_js("innerWidth<=400")
                self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))
                self.js("""navigator.clipboard.writeText=async()=>{throw Error()};
                    document.execCommand=()=>false;document.querySelector('[data-copy=chrome-address]').click()""")
                self.wait_js("document.querySelector('.extension-state').textContent.includes('Ctrl+C')")
                self.assertEqual(self.js("return getSelection().toString()"), 'chrome://extensions/')

    def test_extension_setup_recovers_from_missing_folder_at_narrow_width(self):
        self.view.resize(390,840)
        self.js("document.querySelector('[data-route=settings]').click()")
        self.wait_js("innerWidth<=400 && document.querySelector('.extension-guide summary')")
        with patch('src.web.server.extension_directory', side_effect=ValueError('未找到项目自带的扩展')):
            self.js("document.querySelector('.extension-guide summary').click()")
            self.wait_js("document.querySelector('#extension-state').textContent.includes('未找到')")
            self.assertTrue(self.js("return document.querySelector('.extension-local').hidden"))
            self.js("document.querySelector('.extension-guide summary').click()")
        self.wait_js("!document.querySelector('.extension-guide').open")
        self.js("document.querySelector('.extension-guide summary').click()")
        self.wait_js("!document.querySelector('.extension-local').hidden")
        self.assertTrue(self.js("return document.documentElement.scrollWidth<=innerWidth"))

    def test_settings_explain_automatic_connection_failure_without_manual_configuration(self):
        from pathlib import Path
        self.js("document.querySelector('[data-route=settings]').click();")
        self.wait_js("document.querySelector('#bridge-problem')")
        self.assertFalse(self.js("return !!document.querySelector('#bridge-key');"))
        script=(Path(__file__).resolve().parents[1]/'app/extension/discovery.js').read_text(encoding='utf-8')
        self.js("window.chrome={runtime:{getManifest:()=>({version:'1.1.0'}),sendMessage:async message=>{window.discoveredConnection=message;return {phase:'error',message:'合成测试：连接被阻止'};}}};"+script)
        self.wait_js("document.querySelector('#bridge-problem').textContent.includes('合成测试：连接被阻止')")
        self.assertEqual(self.js("return window.discoveredConnection.origin;"),self.url.rstrip('/'))
        self.assertEqual(self.js("return window.discoveredConnection.key;"),self.service.bridge_key)
        self.assertFalse(self.js("return document.querySelector('#other-view').textContent.includes(window.discoveredConnection.key);"))
        self.js("document.querySelector('[data-action=bridge-retry]').click();")
        self.assertTrue(self.js("return document.querySelector('#toast').textContent.includes('正在重新查找');"))



if __name__ == "__main__":
    unittest.main()
