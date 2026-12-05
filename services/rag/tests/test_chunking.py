from collections.abc import Sequence
from itertools import pairwise

import pytest

from app.ingest.chunking import (
    _group,
    _hard_cut,
    _is_heading_only,
    _last_space,
    _paragraphs,
    _pieces,
    _trim,
    chunk_by_section,
    chunk_fixed,
    chunk_text,
    find_sections,
    heading_of,
)


def assert_tiles(spans: Sequence[tuple[int, int]], start: int, end: int) -> None:
    """So the fulfillment range [start, end], would stick together and there is no spaces"""
    assert spans[0][0] == start
    assert spans[-1][-1] == end
    for (_, e), (s, _) in pairwise(spans):
        assert e == s


TEXT = "CHẨN ĐOÁN: Ung thư vú.\n\nMÔ TẢ:\nVú trái: khối 3,4 cm.\n\nHạch: hai hạch nách.\n\n\nKết thúc."
START = TEXT.index("MÔ TẢ")
END = len(TEXT)


def test_paragraphs_split_at_blank_lines() -> None:
    """Paragraphs split at blank lines."""
    spans = _paragraphs(TEXT, START, END)
    assert [TEXT[s:e].strip() for s, e in spans] == [
        "MÔ TẢ:\nVú trái: khối 3,4 cm.",
        "Hạch: hai hạch nách.",
        "Kết thúc.",
    ]


def test_paragraphs_tile_the_section_with_absolute_positions() -> None:
    """Paragraphs tile the section with absolute positions."""
    assert_tiles(_paragraphs(TEXT, START, END), START, END)


def test_a_section_without_blank_lines_is_one_paragraph() -> None:
    """A section without blank lines is one paragraph."""
    assert _paragraphs("abc\ndef", 0, 7) == [(0, 7)]


# Test _hard_cut
def test_short_paragraph_is_not_cut() -> None:
    """Short paragraph is not cut."""
    text = "Ngắn."
    assert _hard_cut(text, 0, len(text), target=100) == [(0, len(text))]


def test_long_paragraph_is_cut_and_still_tiles() -> None:
    """Long paragraph is cut and still tiles."""
    text = "Câu một dài. " * 30  # ~390 ký tự
    spans = _hard_cut(text, 0, len(text), target=100)
    assert_tiles(spans, 0, len(text))
    assert all(e - s <= 150 for s, e in spans)  # không mảnh nào > 1.5 × target


def test_cut_never_splits_a_decimal() -> None:
    """Cut never splits a decimal."""
    text = "Khối u kích thước 2.5 cm ở vú trái " * 10
    spans = _hard_cut(text, 0, len(text), target=100)
    for s, e in spans:
        assert not text[s:e].endswith("2.")  # không cắt giữa "2.5"


def test_text_without_punctuation_still_terminates() -> None:
    """Text without punctuation still terminates."""
    text = "x" * 500  # không có ". ", "\n" hay dấu cách
    spans = _hard_cut(text, 0, len(text), target=100)
    assert_tiles(spans, 0, len(text))


REPORT = "CHẨN ĐOÁN: Ung thư vú.\n\nMÔ TẢ:\n" + ("khối u vú trái 3,4 cm. " * 10) + "\n\n" + ("Hạch nách nhóm I. " * 10)


def test_short_section_is_one_piece_marked_as_section_start() -> None:
    """Short section is one piece marked as section start."""
    pieces = _pieces(REPORT, find_sections(REPORT), target=100)
    s, e, is_head = pieces[0]
    assert REPORT[s:e].strip() == "CHẨN ĐOÁN: Ung thư vú."
    assert is_head is True


def test_long_section_is_split_and_only_its_first_piece_is_a_section_start() -> None:
    """Long section is split and only its first piece is a section start."""
    pieces = _pieces(REPORT, find_sections(REPORT), target=100)
    heads = [REPORT[s:e].split("\n")[0] for s, e, h in pieces if h]
    assert heads == ["CHẨN ĐOÁN: Ung thư vú.", "MÔ TẢ:"]  # đúng 2 mục → đúng 2 mảnh đầu mục


def test_pieces_tile_the_whole_text_and_none_is_too_long() -> None:
    """Pieces tile the whole text and none is too long."""
    pieces = _pieces(REPORT, find_sections(REPORT), target=100)
    assert_tiles([(s, e) for s, e, _ in pieces], 0, len(REPORT))
    assert all(e - s <= 150 for s, e, _ in pieces)


# Test code_group: group the already-cut pieces without splitting or dropping them.
def test_code_group_matches_manual_example() -> None:
    """Code group matches manual example."""
    pieces = [
        (0, 36, True),
        (36, 84, True),
        (84, 120, False),
        (120, 160, True),
    ]

    groups = _group(pieces, target=150)

    assert groups == [(0, 120), (120, 160)]


def test_code_group_merges_small_section_starts() -> None:
    """Code group merges small section starts."""
    pieces = [(0, 20, True), (20, 40, True), (40, 60, True)]

    assert _group(pieces, target=150) == [(0, 60)]


def test_code_group_starts_new_group_at_section_start_after_target_third() -> None:
    """Code group starts new group at section start after target third."""
    pieces = [(0, 60, True), (60, 80, True)]

    assert _group(pieces, target=150) == [(0, 60), (60, 80)]


def test_code_group_keeps_piece_longer_than_target_intact() -> None:
    """Code group keeps piece longer than target intact."""
    pieces = [(0, 140, True)]

    assert _group(pieces, target=100) == [(0, 140)]


def test_code_group_returns_no_groups_for_empty_input() -> None:
    """Code group returns no groups for empty input."""
    assert _group([], target=150) == []


def test_code_group_groups_tile_the_input_and_keep_the_final_piece() -> None:
    """Code group groups tile the input and keep the final piece."""
    pieces = [
        (0, 36, True),
        (36, 84, True),
        (84, 120, False),
        (120, 160, True),
    ]

    groups = _group(pieces, target=150)

    assert_tiles(groups, pieces[0][0], pieces[-1][1])
    assert groups[-1][1] == pieces[-1][1]


# --- _trim ---------------------------------------------------------------


def test_trim_moves_the_end_back_over_trailing_whitespace() -> None:
    # (24, 54) is 'MÔ TẢ:\nVú trái: khối 3,4 cm.\n\n' in TEXT: two newlines at the end
    """Trim moves the end back over trailing whitespace."""
    assert TEXT[24:54].endswith("\n\n")
    assert _trim(TEXT, 24, 54) == (24, 52)


def test_trim_moves_the_start_forward_over_leading_whitespace() -> None:
    """Trim moves the start forward over leading whitespace."""
    text = "  \n\tHER2 3+"
    assert _trim(text, 0, len(text)) == (4, len(text))


def test_trim_trims_both_ends() -> None:
    """Trim trims both ends."""
    text = "\n  ER âm tính.  \n"
    s, e = _trim(text, 0, len(text))
    assert text[s:e] == "ER âm tính."


def test_trim_leaves_a_chunk_without_extra_whitespace_unchanged() -> None:
    """Trim leaves a chunk without extra whitespace unchanged."""
    text = "Ki-67 45%."
    assert _trim(text, 0, len(text)) == (0, len(text))


def test_trim_of_an_all_whitespace_chunk_is_empty_and_does_not_crash() -> None:
    """Trim of an all whitespace chunk is empty and does not crash."""
    text = "abc \n\t  \n def"
    s, e = _trim(text, 3, 10)  # only the whitespace between "abc" and "def"
    assert s == e
    assert 3 <= s <= 10  # stays inside the chunk


def test_trim_keeps_whitespace_inside_the_chunk() -> None:
    """Trim keeps whitespace inside the chunk."""
    text = "  Vú trái:\nkhối 3,4 cm.  "
    s, e = _trim(text, 0, len(text))
    assert text[s:e] == "Vú trái:\nkhối 3,4 cm."


def test_trim_returns_absolute_positions_in_the_middle_of_the_text() -> None:
    # A chunk that starts after position 0: positions must count from the start of TEXT
    """Trim returns absolute positions in the middle of the text."""
    start = TEXT.index("Hạch") - 2  # include the two newlines before "Hạch"
    end = TEXT.index("Kết thúc")  # include the three newlines after the sentence
    s, e = _trim(TEXT, start, end)
    assert TEXT[s:e] == "Hạch: hai hạch nách."
    assert s == TEXT.index("Hạch")


def test_trim_result_is_still_verbatim_text() -> None:
    """Trim result is still verbatim text."""
    s, e = _trim(TEXT, 0, len(TEXT))
    assert TEXT[s:e] == TEXT.strip()


# --- chunk_by_section ----------------------------------------------------

# The English report from contract/examples/ingest-request.json
SAMPLE = (
    "SPECIMEN: Left breast core biopsy.\n\n"
    "DIAGNOSIS: Invasive ductal carcinoma, grade 2.\n\n"
    "BIOMARKERS: ER positive (90%), PR positive (40%), HER2 3+ by IHC. Ki-67 30%."
)

# The Vietnamese pathology report of the demo breast case (seed/vietnam/cases/breast-her2.ts)
REPORT_VI = (
    "PHIẾU KẾT QUẢ GIẢI PHẪU BỆNH\n"
    "Mã tiêu bản: SYN-GPB-26-1302\n"
    "Bệnh phẩm: A. Sinh thiết lõi kim khối vú trái vị trí 2 giờ. B. Chọc hút tế bào hạch nách trái.\n"
    "Bác sĩ đọc: BS. Vũ Thanh Hương\n\n"
    "CHẨN ĐOÁN:\n"
    "A. Ung thư biểu mô thể ống xâm nhập, độ mô học 3 (Nottingham).\n"
    "B. Có tế bào ung thư biểu mô di căn, phù hợp nguồn gốc từ vú.\n\n"
    "HÓA MÔ MIỄN DỊCH:\n"
    "ER: âm tính (0%). PR: âm tính (0%). HER2: dương tính (3+). Ki-67: 45%.\n\n"
    "NHẬN XÉT: Ung thư vú thể HER2 dương tính, thụ thể nội tiết âm tính."
)


def test_chunk_text_is_verbatim() -> None:
    """Chunk text is verbatim."""
    for text, target in [(SAMPLE, 1000), (SAMPLE, 60), (REPORT_VI, 150)]:
        for c in chunk_by_section(text, target):
            assert c.text == text[c.start : c.end]


def test_parts_count_from_one_and_all_share_the_total() -> None:
    """Parts count from one and all share the total."""
    chunks = chunk_by_section(REPORT_VI, 150)
    assert [c.part for c in chunks] == list(range(1, len(chunks) + 1))
    assert all(c.parts == len(chunks) for c in chunks)


def test_no_text_is_lost() -> None:
    """No text is lost."""
    for text, target in [(SAMPLE, 60), (REPORT_VI, 150), (REPORT_VI, 1000)]:
        chunks = chunk_by_section(text, target)
        covered: set[int] = set()
        for c in chunks:
            covered.update(range(c.start, c.end))
        lost = [i for i, ch in enumerate(text) if not ch.isspace() and i not in covered]
        assert lost == []


def test_chunks_are_in_order_and_do_not_overlap() -> None:
    """Chunks are in order and do not overlap."""
    chunks = chunk_by_section(REPORT_VI, 150)
    for a, b in pairwise(chunks):
        assert a.end <= b.start


def test_no_chunk_is_longer_than_one_and_a_half_targets() -> None:
    """No chunk is longer than one and a half targets."""
    long_text = "MÔ TẢ:\n" + ("Khối u vú trái kích thước 3,4 cm, bờ không đều. " * 60)
    for c in chunk_by_section(long_text, 200):
        assert len(c.text) <= 300


def test_chunks_carry_no_whitespace_at_either_end() -> None:
    """Chunks carry no whitespace at either end."""
    for c in chunk_by_section(REPORT_VI, 150):
        assert c.text == c.text.strip()


def test_small_sections_merge_and_a_new_section_starts_a_chunk() -> None:
    # target 150: SPECIMEN (36) + DIAGNOSIS (48) merge; BIOMARKERS would overflow, so it starts a new chunk
    """Small sections merge and a new section starts a chunk."""
    chunks = chunk_by_section(SAMPLE, 150)
    assert [c.section for c in chunks] == ["SPECIMEN", "BIOMARKERS"]
    assert chunks[1].text.startswith("BIOMARKERS:")


def test_a_short_document_is_one_chunk() -> None:
    """A short document is one chunk."""
    chunks = chunk_by_section(SAMPLE, 1000)
    assert len(chunks) == 1
    assert (chunks[0].part, chunks[0].parts) == (1, 1)
    assert chunks[0].text == SAMPLE


def test_section_is_the_heading_where_the_chunk_starts() -> None:
    """Section is the heading where the chunk starts."""
    chunks = chunk_by_section(REPORT_VI, 150)
    by_section = {c.section: c for c in chunks}
    assert by_section["CHẨN ĐOÁN"].text.startswith("CHẨN ĐOÁN:")
    assert by_section["HÓA MÔ MIỄN DỊCH"].text.startswith("HÓA MÔ MIỄN DỊCH:")


def test_text_before_the_first_heading_has_no_section() -> None:
    """Text before the first heading has no section."""
    chunks = chunk_by_section(REPORT_VI, 150)
    assert chunks[0].text.startswith("PHIẾU KẾT QUẢ GIẢI PHẪU BỆNH")
    assert chunks[0].section is None


def test_a_document_without_headings_has_no_section() -> None:
    """A document without headings has no section."""
    chunks = chunk_by_section("Bệnh nhân ổn định, tiếp tục theo dõi.", 1000)
    assert [c.section for c in chunks] == [None]


def test_empty_or_blank_text_gives_no_chunks() -> None:
    """Empty or blank text gives no chunks."""
    assert chunk_by_section("", 1000) == []
    assert chunk_by_section("  \n\n\t ", 1000) == []


# --- _last_space -------------------------------------------------------------

#            0123456789012345678
LAST_SPACE = "HER2 dương tính 3+"  # spaces at 4 and 10


def test_last_space_returns_the_last_space_in_the_range() -> None:
    """Last space returns the last space in the range."""
    assert _last_space(LAST_SPACE, 0, len(LAST_SPACE)) == 15


def test_last_space_returns_the_position_of_the_space_itself_not_after_it() -> None:
    """Last space returns the position of the space itself not after it."""
    position = _last_space(LAST_SPACE, 0, 8)
    assert position is not None
    assert LAST_SPACE[position] == " "
    assert _last_space(LAST_SPACE, 0, 8) == 4


def test_last_space_finds_a_newline_too() -> None:
    """Last space finds a newline too."""
    text = "CHẨN ĐOÁN:\nUng"
    assert _last_space(text, 0, len(text)) == text.index("\n")


def test_last_space_is_none_when_the_range_has_no_whitespace() -> None:
    """Last space is none when the range has no whitespace."""
    assert _last_space(LAST_SPACE, 5, 10) is None  # "dương"
    assert _last_space("x" * 50, 0, 50) is None


def test_last_space_does_not_look_at_position_hi() -> None:
    # The space at 4 is the end of the range [0, 4): it is outside.
    """Last space does not look at position hi."""
    assert _last_space(LAST_SPACE, 0, 4) is None


def test_last_space_counts_position_lo() -> None:
    """Last space counts position lo."""
    assert _last_space(LAST_SPACE, 4, 8) == 4


def test_last_space_does_not_look_before_lo() -> None:
    """Last space does not look before lo."""
    assert _last_space(LAST_SPACE, 5, 9) is None


def test_last_space_of_an_empty_range_is_none() -> None:
    """Last space of an empty range is none."""
    assert _last_space(LAST_SPACE, 7, 7) is None


def test_last_space_returns_an_absolute_position() -> None:
    # Searching from the middle still counts from the start of the text, not from lo.
    """Last space returns an absolute position."""
    assert _last_space(LAST_SPACE, 6, 18) == 15


# --- chunk_fixed -------------------------------------------------------------

LONG_VI = (
    "Bệnh nhân nữ 52 tuổi, phát hiện khối u vú trái kích thước 3,4 cm qua siêu âm. "
    "Sinh thiết lõi kim cho kết quả ung thư biểu mô thể ống xâm nhập, độ mô học 3. "
    "Hóa mô miễn dịch: ER âm tính, PR âm tính, HER2 dương tính 3+, Ki-67 45%.\n"
    "CT ngực bụng chưa ghi nhận di căn xa. Hội chẩn đề nghị hóa trị tân bổ trợ. "
) * 8


def splits_a_word(text: str, position: int) -> bool:
    """True if position falls between two letters or digits of the same word."""
    return 0 < position < len(text) and text[position - 1].isalnum() and text[position].isalnum()


def test_fixed_chunk_text_is_verbatim() -> None:
    """Fixed chunk text is verbatim."""
    for c in chunk_fixed(LONG_VI, size=200, overlap=50):
        assert c.text == LONG_VI[c.start : c.end]


def test_fixed_chunks_are_never_longer_than_size() -> None:
    """Fixed chunks are never longer than size."""
    assert all(len(c.text) <= 200 for c in chunk_fixed(LONG_VI, size=200, overlap=50))


def test_consecutive_fixed_chunks_overlap() -> None:
    """Consecutive fixed chunks overlap."""
    chunks = chunk_fixed(LONG_VI, size=200, overlap=50)
    assert len(chunks) > 2
    for a, b in pairwise(chunks):
        assert b.start < a.end  # the next chunk starts inside the previous one
        assert b.start > a.start  # but always moves forward


def test_the_overlap_is_at_most_overlap_characters() -> None:
    """The overlap is at most overlap characters."""
    for a, b in pairwise(chunk_fixed(LONG_VI, size=200, overlap=50)):
        assert a.end - b.start <= 50


def test_fixed_chunk_boundaries_never_split_a_word() -> None:
    """Fixed chunk boundaries never split a word."""
    for c in chunk_fixed(LONG_VI, size=200, overlap=50):
        assert not splits_a_word(LONG_VI, c.start), LONG_VI[c.start - 5 : c.start + 5]
        assert not splits_a_word(LONG_VI, c.end), LONG_VI[c.end - 5 : c.end + 5]


def test_fixed_chunks_cover_the_whole_text() -> None:
    """Fixed chunks cover the whole text."""
    chunks = chunk_fixed(LONG_VI, size=200, overlap=50)
    assert chunks[0].start == 0
    assert chunks[-1].end == len(LONG_VI.rstrip())
    covered: set[int] = set()
    for c in chunks:
        covered.update(range(c.start, c.end))
    assert [i for i, ch in enumerate(LONG_VI) if not ch.isspace() and i not in covered] == []


def test_fixed_chunks_carry_no_whitespace_at_either_end() -> None:
    """Fixed chunks carry no whitespace at either end."""
    for c in chunk_fixed(LONG_VI, size=200, overlap=50):
        assert c.text == c.text.strip()


def test_fixed_chunks_have_no_section_and_are_numbered_from_one() -> None:
    """Fixed chunks have no section and are numbered from one."""
    chunks = chunk_fixed(LONG_VI, size=200, overlap=50)
    assert {c.section for c in chunks} == {None}
    assert [c.part for c in chunks] == list(range(1, len(chunks) + 1))
    assert all(c.parts == len(chunks) for c in chunks)


def test_a_text_shorter_than_size_is_one_fixed_chunk() -> None:
    """A text shorter than size is one fixed chunk."""
    chunks = chunk_fixed("HER2 dương tính (3+).", size=800, overlap=150)
    assert [(c.start, c.end, c.part, c.parts) for c in chunks] == [(0, 21, 1, 1)]


def test_a_word_longer_than_size_is_cut_hard_and_still_terminates() -> None:
    # No whitespace at all: _last_space finds nothing, so the chunk is cut at size.
    """A word longer than size is cut hard and still terminates."""
    text = "x" * 500
    chunks = chunk_fixed(text, size=100, overlap=20)
    assert all(len(c.text) <= 100 for c in chunks)
    assert chunks[-1].end == 500
    # No gap between chunks: an off-by-one in the "move to the next word" loop drops one character per cut.
    covered = {i for c in chunks for i in range(c.start, c.end)}
    assert covered == set(range(500))


def test_a_long_unbroken_token_in_normal_text_loses_nothing() -> None:
    # A URL or gene sequence longer than the overlap must not swallow the text after it.
    """A long unbroken token in normal text loses nothing."""
    text = "Xem kết quả tại " + "B" * 300 + " cuối báo cáo."
    chunks = chunk_fixed(text, size=100, overlap=20)
    covered = {i for c in chunks for i in range(c.start, c.end)}
    assert [i for i, ch in enumerate(text) if not ch.isspace() and i not in covered] == []


def test_an_overlap_as_large_as_size_still_terminates() -> None:
    """An overlap as large as size still terminates."""
    chunks = chunk_fixed("một hai ba bốn năm sáu bảy tám chín mười", size=10, overlap=10)
    assert chunks[-1].end == len("một hai ba bốn năm sáu bảy tám chín mười")


def test_empty_or_blank_text_gives_no_fixed_chunks() -> None:
    """Empty or blank text gives no fixed chunks."""
    assert chunk_fixed("") == []
    assert chunk_fixed("   \n\n  ") == []


# --- chunk_text --------------------------------------------------------------


def test_chunk_text_dispatches_on_the_strategy() -> None:
    """Chunk text dispatches on the strategy."""
    assert chunk_text(LONG_VI, "section") == chunk_by_section(LONG_VI)
    assert chunk_text(LONG_VI, "fixed") == chunk_fixed(LONG_VI)


def test_chunk_text_passes_target_chars_to_the_section_strategy() -> None:
    """Chunk text passes target chars to the section strategy."""
    assert chunk_text(LONG_VI, "section", 300) == chunk_by_section(LONG_VI, 300)


def test_chunk_text_of_empty_text_is_empty() -> None:
    """Chunk text of empty text is empty."""
    assert chunk_text("", "section") == []
    assert chunk_text("", "fixed") == []


def test_chunk_text_rejects_an_unknown_strategy() -> None:
    """Chunk text rejects an unknown strategy."""
    with pytest.raises(ValueError):
        chunk_text(LONG_VI, "Section")  # type: ignore[arg-type]


# --- heading_of (from the handout's list) ----------------------------------------


def test_an_uppercase_label_before_a_colon_is_a_heading() -> None:
    """An uppercase label before a colon is a heading."""
    assert heading_of("CHẨN ĐOÁN: Ung thư biểu mô tuyến") == "CHẨN ĐOÁN"
    assert heading_of("DIAGNOSIS: Invasive ductal carcinoma") == "DIAGNOSIS"


def test_a_line_with_lowercase_before_the_colon_is_not_a_heading() -> None:
    """A line with lowercase before the colon is not a heading."""
    assert heading_of("ER positive (90%): yes") is None


# --- heading_of: markdown headings (Handout 2, Bài 10) -------------------------------


@pytest.mark.parametrize(
    ("line", "heading"),
    [
        ("# Abstract", "Abstract"),
        ("## Methods\n", "Methods"),
        ("### Results: overall survival", "Results: overall survival"),
        ("## Điều trị HER2 dương tính", "Điều trị HER2 dương tính"),
        ("##   Spaces around   ", "Spaces around"),
        ("## Closed heading ##", "Closed heading"),
        ("   # Indented up to three spaces", "Indented up to three spaces"),
    ],
)
def test_a_markdown_heading_line_gives_its_title(line: str, heading: str) -> None:
    """A markdown heading line gives its title."""
    assert heading_of(line) == heading


@pytest.mark.parametrize(
    "line",
    [
        "#hashtag without a space",
        "#",
        "##   ",
        "####### seven hashes",
        "    # four spaces is a code block",
        "HER2 #3 is not at the start",
        "Ki-67: 45%",
    ],
)
def test_lines_that_are_not_markdown_headings(line: str) -> None:
    """Lines that are not markdown headings."""
    assert heading_of(line) is None


def test_uppercase_label_headings_still_work_next_to_markdown() -> None:
    """Uppercase label headings still work next to markdown."""
    assert heading_of("KẾT LUẬN: Ung thư vú") == "KẾT LUẬN"


def test_markdown_sections_become_chunk_sections() -> None:
    """Markdown sections become chunk sections."""
    text = "# Abstract\n\nShort summary.\n\n# Methods\n\nWe did things.\n"
    # target 40 > each section (~27 chars): one chunk per section, and the heading opens a new chunk.
    chunks = chunk_by_section(text, 40)
    assert [c.section for c in chunks] == ["Abstract", "Methods"]
    assert all(c.text == text[c.start : c.end] for c in chunks)


# --- Headings stay with their content (Handout 2, Bài 10) ---------------------------
#
# A heading is useless as a chunk on its own: it matches the query's words but holds no answer.

LONG = "Patients were enrolled between 2018 and 2022 at three centres. " * 20  # ~1,300 chars, one paragraph


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("## Results", True),
        ("## Results\n\n### Study cohort\n", True),
        ("FINDINGS:", True),
        ("CHẨN ĐOÁN:\n", True),
        ("CHẨN ĐOÁN: Ung thư vú", False),  # the label line already carries content
        ("## Results\nThe cohort had 213 patients.", False),
        ("Ki-67: 45%", False),
        ("", False),
        ("\n\n", False),
    ],
)
def test_is_heading_only(text: str, expected: bool) -> None:
    """Is heading only."""
    assert _is_heading_only(text) is expected


def test_group_without_text_keeps_the_plain_rule() -> None:
    # A heading piece (0, 10) followed by a piece that would overflow: closed, as before.
    """Group without text keeps the plain rule."""
    assert _group([(0, 10, True), (10, 200, False)], target=100) == [(0, 10), (10, 200)]


def test_a_heading_is_never_a_chunk_on_its_own() -> None:
    """A heading is never a chunk on its own."""
    text = f"# Paper\n\n## Methods\n\n{LONG}\n\n## Results\n\n{LONG}\n"
    chunks = chunk_by_section(text, 1000)
    assert not [c.text for c in chunks if _is_heading_only(c.text)]
    assert all(c.text == text[c.start : c.end] for c in chunks)


def test_a_heading_opens_the_chunk_of_the_content_it_introduces() -> None:
    """A heading opens the chunk of the content it introduces."""
    text = f"## Methods\n\n{LONG}\n"
    first = chunk_by_section(text, 1000)[0]
    assert first.text.startswith("## Methods\n\nPatients were enrolled")
    assert first.section == "Methods"


def test_a_parent_and_child_heading_stay_with_the_first_paragraph() -> None:
    # "## Results" has no text of its own; it must not become a chunk, nor end one.
    """A parent and child heading stay with the first paragraph."""
    text = f"## Results\n\n### Study cohort\n\n{LONG}\n"
    first = chunk_by_section(text, 1000)[0]
    assert first.text.startswith("## Results\n\n### Study cohort\n\nPatients were enrolled")


def test_a_heading_at_the_end_of_a_chunk_moves_to_the_next_one() -> None:
    # "Short intro." is too small to close on its own (< target / 3), so the heading after it
    # is glued on; the long paragraph that follows must then take the heading with it.
    """A heading at the end of a chunk moves to the next one."""
    text = f"Short intro.\n\n## Methods\n\n{LONG}\n"
    chunks = chunk_by_section(text, 1000)
    assert chunks[0].text == "Short intro."
    assert chunks[1].text.startswith("## Methods\n\nPatients")
    assert not any(c.text.rstrip().endswith("## Methods") for c in chunks)


def test_an_uppercase_label_alone_on_its_line_stays_with_its_findings() -> None:
    # Case documents, as in the app seed: "FINDINGS:" on its own line, then findings longer than
    # 1.5 * target, which are hard-cut at a line break. The label must not be cut off alone.
    """An uppercase label alone on its line stays with its findings."""
    text = (
        "FINDINGS:\n"
        "Mammogram: irregular high-density mass with spiculated margins at 2 o'clock.\n"
        "Ultrasound: hypoechoic mass, 2.8 cm, with one abnormal axillary lymph node.\n"
    )
    chunks = chunk_by_section(text, 80)
    assert chunks[0].text.startswith("FINDINGS:\nMammogram")
    assert not any(_is_heading_only(c.text) for c in chunks)


def test_a_document_that_ends_with_a_heading_loses_no_text() -> None:
    """A document that ends with a heading loses no text."""
    text = f"## Methods\n\n{LONG}\n\n## Appendix\n"
    chunks = chunk_by_section(text, 1000)
    assert chunks[-1].text.endswith("## Appendix")
    covered = "".join(text[c.start : c.end] for c in chunks).replace("\n", "").replace(" ", "")
    assert covered == text.replace("\n", "").replace(" ", "")
