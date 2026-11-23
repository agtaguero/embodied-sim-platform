"""Read model roots and COLLADA image references without retaining geometry XML."""
from xml.parsers import expat


MODEL_XML_BYTES = 4 * 1024**2
_MESH_CHUNK = 64 * 1024
_ROOT_CHUNK = 4096
_COLLADA = 'http://www.collada.org/2005/11/COLLADASchema}'


def _parser():
    parser = expat.ParserCreate(namespace_separator='}')

    def reject_doctype(*_):
        raise ValueError('模型 XML 不接受文档类型或外部实体')

    parser.StartDoctypeDeclHandler = reject_doctype
    return parser


class _FoundRoot(Exception):
    """Stop parsing immediately at the document element."""


def _first_element(name, attributes):
    raise _FoundRoot(name)


def has_mujoco_root(stream):
    parser = _parser()
    parser.StartElementHandler = _first_element
    try:
        for _ in range(MODEL_XML_BYTES // _ROOT_CHUNK):
            chunk = stream.read(_ROOT_CHUNK)
            parser.Parse(chunk, not chunk)
            if not chunk:
                break
    except _FoundRoot as found:
        return found.args[0] == 'mujoco'
    except (expat.ExpatError, ValueError):
        return False
    return False


def collada_images(raw):
    """Collect direct image/init_from text in the supported COLLADA namespace."""
    parser = _parser()
    stack, references, text = [], [], []

    def start(name, attributes):
        if name == _COLLADA + 'init_from' and stack and stack[-1] == _COLLADA + 'image':
            text.clear()
            parser.CharacterDataHandler = text.append
        stack.append(name)

    def end(name):
        stack.pop()
        if name == _COLLADA + 'init_from' and stack and stack[-1] == _COLLADA + 'image':
            parser.CharacterDataHandler = None
            if text:
                references.append(''.join(text).strip())

    parser.StartElementHandler, parser.EndElementHandler = start, end
    data = memoryview(raw)
    try:
        for offset in range(0, len(data), _MESH_CHUNK):
            parser.Parse(data[offset:offset + _MESH_CHUNK], False)
        parser.Parse(b'', True)
    except expat.ExpatError as exc:
        raise ValueError('COLLADA XML 格式无效：' + str(exc)) from exc
    return references
