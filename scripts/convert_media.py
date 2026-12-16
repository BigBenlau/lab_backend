"""管理服务一次只调用一个短时转换进程。只读标准输入，结果只写标准输出。"""
import io
import re
import resource
import subprocess
import sys

MIB = 1024 * 1024
MAX_PIXELS = 25_000_000
FORMATS = {'.jpg': 'JPEG', '.jpeg': 'JPEG', '.png': 'PNG', '.webp': 'WEBP'}
# 论文允许跳页和普通超链接。拒绝自动动作、脚本、多媒体、表单及附件。
UNSAFE_KEYS = {'/AA', '/JS', '/JavaScript', '/EmbeddedFiles', '/EF', '/XFA', '/RichMediaContent',
               '/Collection', '/Launch', '/3DD', '/Sound', '/Movie', '/Rendition'}
UNSAFE_ACTIONS = {'/JavaScript', '/Launch', '/GoToR', '/GoToE', '/SubmitForm', '/ImportData',
                  '/Rendition', '/Movie', '/Sound', '/RichMediaExecute', '/GoTo3DView', '/Thread'}


def inspect_pdf(pdf):
    """遍历间接对象及其直接子项，避免跟随引用环。不在这里解释文档中的脚本。"""
    import pikepdf as pdf_lib
    if pdf.is_encrypted or not pdf.pages or pdf.check_pdf_syntax():
        raise ValueError
    signed = False
    stack = list(pdf.objects)
    while stack:
        obj = stack.pop()
        if isinstance(obj, (pdf_lib.Dictionary, pdf_lib.Stream)):
            keys = set(obj.keys())
            if keys & UNSAFE_KEYS or str(obj.get('/S', '')) in UNSAFE_ACTIONS:
                raise ValueError
            if str(obj.get('/Type', '')) == '/EmbeddedFile' or str(obj.get('/Subtype', '')) in {
                    '/RichMedia', '/FileAttachment', '/Screen', '/3D'}:
                raise ValueError
            if '/OpenAction' in keys and not isinstance(obj.OpenAction, pdf_lib.Array):
                raise ValueError
            if str(obj.get('/S', '')) == '/URI' and not re.match(r'^(?:https?://|mailto:)', str(obj.get('/URI', '')), re.I):
                raise ValueError
            if '/ByteRange' in keys or str(obj.get('/FT', '')) == '/Sig' or str(obj.get('/Type', '')) == '/Sig':
                signed = True
            children = (v for _, v in obj.items())
        elif isinstance(obj, pdf_lib.Array):
            children = iter(obj)
        else:
            continue
        stack.extend(v for v in children if isinstance(v, (pdf_lib.Array, pdf_lib.Dictionary)) and not v.is_indirect)
    return len(pdf.pages), signed


def optimize_pdf(raw):
    """严格检查原件后才可回退。带签名的文件按原字节保存。"""
    import pikepdf
    if not raw.startswith(b'%PDF-') or not raw.rstrip().endswith(b'%%EOF'):
        raise ValueError
    with pikepdf.open(io.BytesIO(raw), attempt_recovery=False) as pdf:
        pages, signed = inspect_pdf(pdf)
        # 即使只重排对象也会改变签名覆盖的字节。这里只识别签名标记，不验证签名真伪。
        if signed:
            return raw
        try:
            result = io.BytesIO()
            pdf.save(result, object_stream_mode=pikepdf.ObjectStreamMode.generate,
                     compress_streams=True, recompress_flate=True)
            # 体积缩小后重新打开结果，再核对安全检查和页数，避免保存不完整的输出。
            if result.tell() < len(raw):
                result.seek(0)
                with pikepdf.open(result, attempt_recovery=False) as checked:
                    if inspect_pdf(checked) == (pages, False):
                        return result.getvalue()
        except Exception:
            # 优化失败不丢弃已验证的论文；原件的验证异常不会走到这里。
            pass
    return raw


def svg_png(raw, edge):
    """只把静态 SVG 经标准输入交给 librsvg，禁止 DTD、脚本、外部引用和内嵌文件。"""
    from defusedxml import ElementTree
    root = ElementTree.fromstring(raw, forbid_dtd=True)
    ns = '{http://www.w3.org/2000/svg}'
    if root.tag != ns + 'svg' or b'<?xml-stylesheet' in raw:
        raise ValueError
    for count, node in enumerate(root.iter(), 1):
        tag = node.tag.removeprefix(ns).lower()
        if (count > 100000 or not node.tag.startswith(ns) or
                tag in {'script', 'image', 'feimage', 'foreignobject', 'iframe', 'audio', 'video', 'set'}
                or tag.startswith('animate')):
            raise ValueError
        for key, value in node.attrib.items():
            attr = key.rsplit('}', 1)[-1].lower()
            if attr.startswith('on') or attr in {'src', 'base'} or (attr == 'href' and not value.startswith('#')):
                raise ValueError
        for value in [*node.attrib.values(), node.text if tag == 'style' else '']:
            # 允许图内渐变、裁切等 #id 引用。
            text = re.sub(r"""url\(\s*['"]?#[\w.:-]+['"]?\s*\)""", '', value or '', flags=re.I)
            if re.search(r'url\s*\(|@import|\\|/\*', text, re.I):
                raise ValueError
    width, height = (re.fullmatch(r'([0-9.]+)(?:px)?', root.get(k, '')) for k in ('width', 'height'))
    if width and height and float(width[1]) * float(height[1]) > MAX_PIXELS:
        raise ValueError
    # 序列化已校验的树，去除处理指令；无文件名及基准路径。
    return subprocess.run(['rsvg-convert', '--keep-aspect-ratio', '-w', str(edge), '-h', str(edge)],
                          input=ElementTree.tostring(root), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=True, timeout=7).stdout


def image_bytes(raw, suffix, edge):
    """按真实格式解码，修正方向并重新编码，不传递 EXIF、评论或原始文件。"""
    from PIL import Image, ImageOps
    if suffix == '.svg':
        raw, suffix = svg_png(raw, edge), '.png'
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    with Image.open(io.BytesIO(raw), formats=[FORMATS[suffix]]) as image:
        if image.width * image.height > MAX_PIXELS or getattr(image, 'is_animated', False):
            raise ValueError
        image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(image)
        image = image.convert('RGBA' if image.has_transparency_data else 'RGB')
        image.info.clear()
        result = io.BytesIO()
        image.save(result, 'WEBP', quality=88, method=4)
        return result.getvalue()


def main():
    """限制单次转换的 CPU、地址空间、输出和输入。父进程另外实施墙钟超时。"""
    resource.setrlimit(resource.RLIMIT_CPU, (10, 12))
    if sys.platform == 'linux':
        resource.setrlimit(resource.RLIMIT_AS, (320 * MIB, 320 * MIB))
    suffix, edge = sys.argv[1:]
    raw = sys.stdin.buffer.read(10 * MIB + 1)
    if not 0 < len(raw) <= 10 * MIB:
        raise ValueError
    data = optimize_pdf(raw) if suffix == '.pdf' else image_bytes(raw, suffix, int(edge))
    if not 0 < len(data) <= 10 * MIB:
        raise ValueError
    sys.stdout.buffer.write(data)


if __name__ == '__main__':
    try:
        main()
    except FileNotFoundError:
        sys.exit(3)
    except Exception:
        # 不把文件内容、库的错误或私有路径传给浏览器或日志。
        sys.exit(2)
