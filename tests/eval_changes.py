"""Đo model thật tách và đặt đúng chỗ các thay đổi, trên bốn kiểu viết BRD yêu cầu thay đổi (nội dung hư cấu).

  python -m tests.eval_changes          # dùng model trong .env; chỉ đọc, không đụng database

Mỗi thay đổi mong đợi: (chỗ cũ trong BRD gốc, chữ phải có trong nội dung mới, chữ không được còn).
"""
import sys
import time

from app.change_requests import _similarity
from app.changes import extract, fit, locate, places, text_of
from app.config import load_settings
from app.llm import create_llm
from app.parsers import Block
from app.search import OllamaEmbedder
from app.versions import outline
from tests.test_versions import doc

BASE = doc(
    "# 1. Mở thẻ tín dụng", "Bước 1: Khách hàng điền đơn trên ứng dụng.", "Bước 2: Khách hàng nhập mã OTP để xác nhận đơn.",
    "Bước 3: Giao dịch viên gọi điện xác minh thông tin trong 3 ngày làm việc.", "Bước 4: Trưởng phòng phê duyệt hồ sơ.",
    "Bước 5: Thẻ được gửi qua bưu điện.",
    "# 2. Khoá thẻ", "Bước 1: Khách hàng gọi tổng đài.", "Bước 2: Tổng đài viên hỏi ba câu xác minh.", "Bước 3: Hệ thống khoá thẻ sau 15 phút.",
    "# 3. Biểu phí") + [Block("table", rows=[["Loại phí", "Mức phí"], ["Phát hành lại thẻ", "100.000 đồng"], ["Rút tiền mặt", "4%"]])]

CASES = {
    "từng bước, hiện trạng rồi sửa thành": (doc(
        "# Yêu cầu thay đổi luồng mở thẻ", "Lý do: khách phàn nàn quy trình chậm.",
        "# Bước 2", "Hiện trạng: Khách hàng nhập mã OTP để xác nhận đơn.", "Sẽ sửa thành: Khách hàng xác thực khuôn mặt để xác nhận đơn.",
        "# Bước 3", "Hiện trạng: Giao dịch viên gọi điện xác minh trong 3 ngày.", "Sẽ sửa thành: Hệ thống tự đối chiếu với cơ sở dữ liệu dân cư trong 5 phút."),
        [("Bước 2: Khách hàng nhập", "xác thực khuôn mặt", "OTP"), ("Bước 3: Giao dịch viên", "cơ sở dữ liệu dân cư", "gọi điện")]),
    "bảng ba cột": (doc("# Nội dung thay đổi luồng khoá thẻ") + [Block("table", rows=[
        ["Bước", "Hiện trạng", "Đề xuất thay đổi"], ["Bước 1", "Khách hàng gọi tổng đài", "Khách hàng bấm Khoá thẻ trên ứng dụng"],
        ["Bước 2", "Tổng đài viên hỏi ba câu xác minh", "Khách hàng xác thực bằng sinh trắc học"], ["Bước 3", "Khoá thẻ sau 15 phút", "Khoá thẻ ngay lập tức"]])],
        [("Bước 1: Khách hàng gọi", "bấm Khoá thẻ", "gọi tổng đài"), ("Bước 2: Tổng đài", "sinh trắc học", "ba câu"), ("Bước 3: Hệ thống khoá", "ngay lập tức", "15 phút")]),
    "hiện trạng và thay đổi ở hai phần": (doc(
        "# 1. Hiện trạng", "Bước 1: Khách hàng điền đơn trên ứng dụng.", "Bước 4: Trưởng phòng phê duyệt hồ sơ.", "Bước 5: Thẻ được gửi qua bưu điện.",
        "# 2. Nội dung sửa đổi", "Bước 4: Hệ thống tự động phê duyệt hồ sơ có điểm tín dụng từ 700.", "Bước 5: Khách hàng nhận thẻ phi vật lý trên ứng dụng.",
        "Bước 1 giữ nguyên."),
        [("Bước 4: Trưởng phòng", "điểm tín dụng từ 700", "Trưởng phòng"), ("Bước 5: Thẻ", "phi vật lý", "bưu điện")]),
    "câu văn đổi từ A thành B": (doc(
        "Điều chỉnh phí phát hành lại thẻ từ 100.000 đồng thành 50.000 đồng.", "Bổ sung bước 6 sau khi gửi thẻ: Hệ thống nhắn tin hướng dẫn kích hoạt thẻ.",
        "Các nội dung khác giữ nguyên. Áp dụng từ 01/03/2027."),
        [("100.000 đồng", "50.000 đồng", "100.000"), ("Bước 5: Thẻ", "nhắn tin hướng dẫn", "Điều chỉnh")]),
}


def main() -> int:
    settings = load_settings()
    llm = create_llm(settings)
    embedder = OllamaEmbedder(settings.embedding_model, settings.ollama_base_url) if settings.embedding_model else None
    spots = places(outline(BASE))
    similarity = _similarity(embedder, [p.text for p in spots])
    total = good = extra = 0
    for name, (blocks, wanted) in CASES.items():
        began = time.monotonic()
        changes, unused = extract(llm, blocks, settings.build_effort)
        print(f"\n== {name}: {len(changes)} thay đổi, {time.monotonic() - began:.0f} giây")
        results = []
        for change in changes:
            found = locate(change, spots, similarity)
            target = found["targets"][0]
            old = text_of(spots, target["start"], target["end"])
            new = fit(change, "" if change["kind"] == "add" else old)
            results.append((old, new))
            print(f"  [{change['kind']}] {'chắc' if found['sure'] else 'cần xem'} | {old!r} -> {new!r}")
        for place, must, must_not in wanted:
            total += 1
            ok = any(old.startswith(place) and must in new and must_not not in new for old, new in results)
            good += ok
            if not ok:
                print(f"  THIẾU hoặc SAI: {place!r} -> {must!r}")
        extra += max(0, len(changes) - len(wanted))
        print("  Dòng chưa dùng:", unused)
    print(f"\nĐúng {good}/{total} thay đổi, thừa {extra}.")
    return int(good < total)


if __name__ == "__main__":
    sys.exit(main())
