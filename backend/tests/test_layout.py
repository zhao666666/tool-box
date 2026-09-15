"""版面重建单元测试：段落聚类、标题检测、行拼接。"""
from app.core.layout import build_paragraphs, join_lines
from app.core.ocr.base import TextBlock


def block(x0, y0, x1, y1, text, score=0.99):
    return TextBlock(box=[[x0, y0], [x1, y0], [x1, y1], [x0, y1]], text=text, score=score)


def test_split_paragraphs_by_vertical_gap():
    blocks = [
        block(100, 100, 500, 130, "第一段第一行"),
        block(100, 140, 520, 170, "第一段第二行"),  # 行距 10 < 0.8*30，同段
        block(100, 220, 480, 250, "第二段第一行"),  # 行距 50 > 24，分段
    ]
    paras = build_paragraphs(blocks)
    assert len(paras) == 2
    assert paras[0].lines[-1].text == "第一段第二行"
    assert paras[1].lines[0].text == "第二段第一行"


def test_split_paragraphs_by_indent():
    blocks = [
        block(100, 100, 500, 130, "段落开始"),
        block(130, 140, 500, 170, "明显缩进的新段"),  # 缩进 30 > 0.8*30，分段
    ]
    paras = build_paragraphs(blocks)
    assert len(paras) == 2


def test_heading_detection_by_height():
    blocks = [
        block(100, 50, 400, 105, "大标题"),  # 行高 55
        block(100, 200, 500, 230, "正文内容行"),  # 行高 30
        block(100, 240, 520, 270, "正文另一行"),
    ]
    paras = build_paragraphs(blocks)
    assert len(paras) >= 2
    assert paras[0].is_heading is True
    assert paras[0].rel_size > 1.18
    assert paras[1].is_heading is False


def test_join_lines_cjk_no_space():
    assert join_lines(["你好", "世界"]) == "你好世界"


def test_join_lines_ascii_with_space():
    assert join_lines(["hello", "world"]) == "hello world"


def test_join_lines_mixed():
    assert join_lines(["数量是", "100"]) == "数量是100"


def test_empty_input():
    assert build_paragraphs([]) == []


def test_low_score_filtered():
    blocks = [
        block(100, 100, 500, 130, "正常行"),
        block(100, 140, 500, 170, "低分行", score=0.2),
    ]
    paras = build_paragraphs(blocks)
    assert len(paras) == 1
    assert "低分行" not in paras[0].text
