"""Đo tìm kiếm: từ khoá, ngữ nghĩa, và cả hai, trên 40 mục quy định hư cấu và câu hỏi diễn đạt khác tài liệu.

  docker compose run --rm -v "$PWD/tests:/srv/tests" wiki python -m tests.eval_search [--expand]

Cần Ollama có model EMBEDDING_MODEL (mặc định bge-m3). --expand: thêm bước LLM mở rộng câu hỏi như khi chạy thật.
Dùng database wiki_test và XOÁ SẠCH nó mỗi lần chạy; không đụng dữ liệu thật.
"""
import os
import sys
import time

import psycopg

from app.config import load_settings
from app.db import Database
from app.llm import create_llm
from app.qa import EXPAND_SYSTEM, Queries
from app.search import OllamaEmbedder, Search, fold

CHUNK_LIMIT, SMALL_LIMIT = 12, 6  # số đoạn đưa cho Claude và cho Qwen

SECTIONS = """Hoàn trả phí giao dịch|Phí thu sai được hoàn trả vào tài khoản nguồn trong 3 ngày làm việc.
Phong toả tài khoản|Tài khoản bị phong toả khi có văn bản của cơ quan có thẩm quyền hoặc có dấu hiệu gian lận.
Đóng tài khoản|Khách hàng nộp yêu cầu chấm dứt sử dụng tài khoản tại quầy, số dư còn lại được chi trả bằng tiền mặt.
Cấp lại mã PIN|Chủ thẻ quên mã PIN xác thực khuôn mặt trên ứng dụng để nhận mã mới.
Thẻ thất lạc|Chủ thẻ báo mất qua tổng đài, thẻ bị khoá ngay và phát hành thẻ thay thế trong 5 ngày.
Phí thường niên|Thẻ ghi nợ thu 50.000 VND mỗi năm, thẻ tín dụng thu 300.000 VND mỗi năm.
Hạn mức rút tiền ATM|Mỗi lần rút tối đa 5.000.000 VND, mỗi ngày tối đa 50.000.000 VND.
Lãi suất tiền gửi có kỳ hạn|Kỳ hạn 6 tháng hưởng 4,8% một năm, kỳ hạn 12 tháng hưởng 5,5% một năm.
Tất toán trước hạn|Khoản tiền gửi tất toán trước ngày đáo hạn hưởng lãi suất không kỳ hạn.
Tái tục tiền gửi|Đến ngày đáo hạn, gốc và lãi tự động chuyển sang kỳ hạn mới nếu không có chỉ thị khác.
Điều kiện vay tín chấp|Khách hàng từ 22 tuổi, thu nhập từ 8.000.000 VND một tháng, không có nợ nhóm 2 trở lên.
Trả nợ trước hạn|Khách hàng tất toán khoản vay sớm chịu phí 3% trên dư nợ gốc còn lại.
Cơ cấu lại thời hạn trả nợ|Khách hàng suy giảm thu nhập được xem xét gia hạn khoản vay tối đa 12 tháng.
Quá hạn thanh toán|Dư nợ chậm trả chịu lãi suất bằng 150% lãi suất trong hạn.
Tài sản bảo đảm|Bất động sản thế chấp được định giá lại mỗi 12 tháng.
Giải ngân|Tiền vay được chuyển vào tài khoản bên thụ hưởng sau khi hợp đồng có hiệu lực.
Định danh khách hàng|Khách hàng cung cấp căn cước công dân còn hiệu lực và ảnh chân dung.
Cập nhật thông tin cá nhân|Thay đổi số điện thoại phải thực hiện tại quầy, thay đổi địa chỉ thực hiện trên ứng dụng.
Uỷ quyền giao dịch|Người được uỷ quyền xuất trình văn bản có công chứng, thời hạn tối đa 12 tháng.
Khách hàng chưa thành niên|Người từ đủ 15 tuổi được tự mở tài khoản, dưới 15 tuổi thông qua người giám hộ.
Khoá đăng nhập|Nhập sai mật khẩu 5 lần thì tài khoản ứng dụng bị khoá trong 30 phút.
Đăng ký thiết bị mới|Khi đổi điện thoại, khách hàng xác thực sinh trắc học và chờ 24 giờ mới được chuyển khoản.
Thông báo biến động số dư|Tin nhắn SMS thu 11.000 VND mỗi tháng, thông báo trên ứng dụng miễn phí.
Giao dịch nghi ngờ rửa tiền|Giao dịch viên lập báo cáo STR gửi bộ phận tuân thủ trong ngày.
Bảo mật thông tin khách hàng|Nhân viên không cung cấp thông tin khách hàng cho bên thứ ba khi chưa có văn bản đồng ý.
Khiếu nại|Bộ phận chăm sóc khách hàng phản hồi khiếu nại bằng văn bản trong 15 ngày.
Tra soát liên ngân hàng|Yêu cầu tra soát được gửi qua hệ thống Napas, mã lỗi TS-07 là ngân hàng nhận từ chối.
Chuyển tiền quốc tế|Khách hàng cung cấp mã SWIFT và chứng từ chứng minh mục đích chuyển tiền.
Mua bán ngoại tệ|Tỷ giá áp dụng theo thời điểm giao dịch, niêm yết lúc 8 giờ 30 mỗi ngày.
Giờ giao dịch tại quầy|Chi nhánh phục vụ từ 8 giờ đến 16 giờ 30, nghỉ thứ Bảy và Chủ nhật.
Phân quyền phê duyệt|Giao dịch trên 500.000.000 VND do giám đốc chi nhánh phê duyệt.
Kiểm quỹ cuối ngày|Thủ quỹ đối chiếu tiền mặt thực tế với sổ quỹ trước 17 giờ.
Chênh lệch quỹ|Thiếu quỹ phải lập biên bản và báo cáo trưởng phòng trong ngày.
Lưu trữ chứng từ|Chứng từ giao dịch được lưu 10 năm, chứng từ mở tài khoản lưu 20 năm.
Hoá đơn điện tử|Khách hàng doanh nghiệp nhận hoá đơn qua thư điện tử vào ngày 5 hằng tháng.
Trả lương qua tài khoản|Doanh nghiệp gửi bảng kê trước 15 giờ, tiền về tài khoản người lao động trong ngày.
Tích điểm thưởng|Mỗi 1.000 VND chi tiêu bằng thẻ tín dụng được 1 điểm, điểm có hiệu lực 24 tháng.
Trả góp qua thẻ|Giao dịch từ 3.000.000 VND được chuyển đổi trả góp kỳ hạn 3, 6 hoặc 12 tháng.
Sự cố hệ thống|Khi hệ thống lõi ngừng hoạt động, chi nhánh chuyển sang quy trình thủ công BCP-02.
Đào tạo nhân viên mới|Nhân viên mới hoàn thành 40 giờ đào tạo nghiệp vụ trước khi giao dịch với khách.""".splitlines()

# Câu hỏi | tên mục đúng. Nhóm đầu dùng từ khác tài liệu, nhóm sau dùng mã hoặc từ có sẵn.
PARAPHRASED = """bị trừ tiền nhầm thì bao giờ nhận lại|Hoàn trả phí giao dịch
công an yêu cầu chặn tiền của khách thì sao|Phong toả tài khoản
không muốn dùng ngân hàng này nữa|Đóng tài khoản
không nhớ mật mã của thẻ|Cấp lại mã PIN
làm rơi ví có thẻ bên trong|Thẻ thất lạc
gửi tiết kiệm nửa năm được bao nhiêu phần trăm|Lãi suất tiền gửi có kỳ hạn
cần tiền gấp muốn lấy sổ tiết kiệm ra sớm|Tất toán trước hạn
sổ hết hạn mà quên ra ngân hàng|Tái tục tiền gửi
lương 10 triệu có được cho mượn tiền không|Điều kiện vay tín chấp
có tiền muốn trả hết nợ luôn|Trả nợ trước hạn
mất việc không có khả năng đóng tiền vay hằng tháng|Cơ cấu lại thời hạn trả nợ
đóng tiền vay trễ bị phạt thế nào|Quá hạn thanh toán
con tôi học lớp 6 có mở được không|Khách hàng chưa thành niên
nhờ vợ đi làm giao dịch thay|Uỷ quyền giao dịch
mới mua iPhone sao chưa gửi tiền đi được|Đăng ký thiết bị mới
khách phàn nàn thì mấy hôm phải trả lời|Khiếu nại
mấy giờ ngân hàng đóng cửa|Giờ giao dịch tại quầy
đếm tiền cuối buổi bị hụt|Chênh lệch quỹ
người lạ hỏi số dư của khách có được nói không|Bảo mật thông tin khách hàng
mạng sập thì làm việc kiểu gì|Sự cố hệ thống""".splitlines()
EXACT = """ma loi TS-07 la gi|Tra soát liên ngân hàng
BCP-02|Sự cố hệ thống
báo cáo STR|Giao dịch nghi ngờ rửa tiền
mã SWIFT|Chuyển tiền quốc tế
phi thuong nien the tin dung|Phí thường niên
hạn mức rút tiền ATM một ngày|Hạn mức rút tiền ATM
lưu chứng từ mở tài khoản mấy năm|Lưu trữ chứng từ
ai phê duyệt giao dịch trên 500 triệu|Phân quyền phê duyệt""".splitlines()


def main() -> None:
    settings = load_settings()
    base = os.environ.get("TEST_DATABASE_URL") or settings.database_url.rsplit("/", 1)[0] + "/wiki_test"
    assert psycopg.conninfo.conninfo_to_dict(base)["dbname"].endswith("_test")
    with psycopg.connect(base, autocommit=True) as con:
        con.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    db = Database(base)
    try:
        embedder = OllamaEmbedder(settings.embedding_model or "bge-m3", settings.ollama_base_url)
        run(db, embedder, create_llm(settings) if "--expand" in sys.argv else None)
    finally:
        db.close()


def run(db: Database, embedder, llm) -> None:
    ids = {}
    with db.connect() as con:
        doc = con.execute("""INSERT INTO documents (title, source_type, source_ref, content_hash, uploaded_by)
                             VALUES ('Quy định', 'docx', 'eval.docx', '-', 'eval') RETURNING id""").fetchone()["id"]
        for n, line in enumerate(SECTIONS):
            title, text = line.split("|")
            heading = f"Quy định > {title}"
            ids[title] = con.execute("""INSERT INTO chunks (document_id, ord, heading, text, hash, fts)
                                        VALUES (%s,%s,%s,%s,%s,to_tsvector('simple',%s)) RETURNING id""",
                                     (doc, n, heading, text, str(n), fold(f"{heading}\n{text}"))).fetchone()["id"]
    keyword, both = Search(db, None), Search(db, embedder)
    started = time.time()
    print(f"Tạo embedding cho {both.index_missing()} đoạn: {time.time() - started:.1f}s")

    def semantic(queries, limit):
        with db.connect() as con:
            return both._semantic(con, embedder.query(queries[0]), limit)

    methods = {"từ khoá": keyword.chunks, "ngữ nghĩa, câu gốc": semantic, "cả hai": both.chunks}
    for label, cases in (("DIỄN ĐẠT KHÁC TÀI LIỆU", PARAPHRASED), ("MÃ VÀ TỪ CÓ SẴN", EXACT)):
        ranks = {m: [] for m in methods}
        print(f"\n{label} (thứ hạng của mục đúng, - là không có trong {CHUNK_LIMIT} kết quả)")
        for case in cases:
            question, title = case.split("|")
            queries = [question]
            if llm:
                queries += llm.structured(EXPAND_SYSTEM, question, Queries, "low").queries[:4]
            for method, search in methods.items():
                found = search(queries, CHUNK_LIMIT)
                ranks[method].append(found.index(ids[title]) + 1 if ids[title] in found else None)
            print(f"  {question:<52}", *(f"{m}: {r[-1] or '-'}" for m, r in ranks.items()), sep="  ")
        for method, values in ranks.items():
            hit = [v for v in values if v]
            print(f"  => {method}: đứng đầu {sum(v == 1 for v in hit)}/{len(values)}, trong 3 kết quả đầu "
                  f"{sum(v <= 3 for v in hit)}/{len(values)}, trong {SMALL_LIMIT}: {sum(v <= SMALL_LIMIT for v in hit)}/{len(values)}, trong {CHUNK_LIMIT}: {len(hit)}/{len(values)}")


if __name__ == "__main__":
    main()
