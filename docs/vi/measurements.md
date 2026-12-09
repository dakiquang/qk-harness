# Số đo

[English](../en/measurements.md) · [Hướng dẫn](guide.md)

Mỗi phần tuỳ chọn của harness phải cho thấy nó thay đổi điều gì. Đây là các lần chạy thật bằng `qk-harness eval`, Codex `gpt-6.1-terra` làm và Claude (`claude:`) review, trên qk v0.9.0 ngày 23/11/2026 (hợp đồng) và qk v0.10.0 ngày 24/11/2026 (review từng task, task song song). Mỗi ô là **một lần chạy**, nên một khác biệt đơn lẻ có thể chỉ là dao động.

Trong eval, `totals.cost_usd` và `totals.seconds` chỉ cộng các giá trị được từng lượt báo. `cost_unreported` và `seconds_unreported` đếm số lượt thiếu giá trị tương ứng hoặc có giá trị null; `usage` thiếu hoặc null cũng khiến chi phí không được báo. Zero là giá trị đã báo, không phải thiếu. Counter khác zero nghĩa là tổng tương ứng chỉ gồm phần đã biết, không phải tổng đầy đủ; chi phí được báo không phải hoá đơn. `unreported` vẫn đếm các lượt không có usage, còn `tokens` bằng input cộng output, không cộng cached lần nữa.

## Bài đo

Chỉ hai bài eval của qk là bài xây và đi qua được harness: `csv-export` (thêm module và test) và `pagination-empty-page` (tìm và sửa lỗi, thêm test hồi quy). Cả hai chỉ có một task, nên task song song được đo trên một việc thật có hai task (bên dưới). Baseline: một lượt skill của qk, lấy từ `evals/baseline.json`: 6/6 ở cả hai bài, 88 đến 372 nghìn token, 35 đến 41 giây.

## Có và không có hợp đồng

| Bài | Có hợp đồng | Không hợp đồng (`--no-contract`) |
|---|---|---|
| `csv-export` | 6/6; 425.812 token; 197 s; 0,28 USD | 6/6; 281.562 token; 130 s; 0,18 USD |
| `pagination-empty-page` | 6/6; 406.222 token; 152 s; 0,24 USD | 5/6; 291.408 token; 109 s; 0,16 USD |

Cột USD chỉ là phần của Claude; Codex không báo chi phí.

- Không có hợp đồng, worker viết một test đòi hỏi hành vi đề không nêu (marker rỗng nghĩa là "còn trang"); bản sửa đúng làm test hỏng, và cả review task lẫn review tích hợp đều không bắt. Có hợp đồng, câu dặn "chỉ test điều plan yêu cầu" và review hợp đồng ngăn được lỗi này.
- Bước hợp đồng tốn thêm khoảng 45 đến 50% token và 40 đến 50% thời gian.
- Quyết định: giữ hợp đồng bật mặc định. So sánh này lẫn hai yếu tố (bước hợp đồng và câu dặn chỉ nằm trong prompt hợp đồng) và mỗi ô chỉ một lần chạy.

## Có và không có review từng task

Cả bốn lượt đều bật hợp đồng.

| Bài | Có review từng task (`--task-review`) | Không |
|---|---|---|
| `csv-export` | 6/6; 392.368 token; 188 s; 0,29 USD | 6/6; 332.137 token; 178 s; 0,19 USD |
| `pagination-empty-page` | 6/6; 373.729 token; 160 s; 0,24 USD | 6/6; 334.396 token; 136 s; 0,16 USD |

- Không có review từng task, cả hai bài vẫn đạt 6/6, ít hơn 11 đến 15% token, 5 đến 15% thời gian và khoảng một phần ba chi phí Claude. Review tích hợp vẫn chạy.
- Hai bài này chỉ có một task, nên review mà cờ này bỏ đi gần như trùng hẳn với review tích hợp. Các lần chạy hai task bên dưới dẫn tới mặc định 09/12.

### Job hai task (09/12/2026)

Bốn job Medium trên một bài hai task (hai exporter `csv` và `json` độc lập, chấm bằng `evals/reliability-pilot/check.py`), harness `368e7da`, qk v0.12.1, có hợp đồng, hai task song song, dừng ở `pr.open`. Mỗi cấu hình hai lần.

| | Có review từng task | Không |
|---|---|---|
| Oracle `--task all` | đạt 2/2 | đạt 2/2 |
| Lượt model | 8 | 6 |
| Token (trung bình) | 574.526 | 469.247 (−18%) |
| Chi phí Claude (trung bình) | 0,36 USD | 0,20 USD (−45%) |
| Giây các lượt (trung bình) | 207 | 190 |
| Finding | từng task 0, tích hợp 0 | tích hợp 0 |

Trên mọi state job harness trên máy người duy trì (27 job, 14 lượt review từng task, 6 lượt trong job nhiều task), chưa review từng task hay review tích hợp nào báo finding blocker hoặc important.

- Quyết định (09/12/2026): review từng task **tắt theo mặc định**; `--task-review` bật lại. Review tích hợp, khác họ model, vẫn là lần kiểm cuối; hợp đồng vẫn bật. Job ủy quyền vẫn bắt buộc review từng task. Bài không có lỗi cài sẵn, nên các lần chạy này đo chi phí, không đo khả năng bắt lỗi.

## Task song song và tuần tự

Cùng một việc có hai task (ba sửa nhỏ trong `harness/evaluate.py`; finding của review trong `status JOB`, kèm docs), chạy thành hai job Medium trên bản clone tạm của repo này, không có bước hợp đồng, tới `pr.open`.

| | Song song (mặc định) | Tuần tự (`--sequential`) |
|---|---|---|
| Cả job | 653 s | 766 s |
| Giai đoạn task (build và review) | 300 s | 411 s |
| Token | 1.424.166 | 1.437.947 |
| Chi phí Claude | 0,50 USD | 0,45 USD |
| Bộ test sau tích hợp | 117 test OK | 117 test OK |
| Finding của review | không có | 3 nit |

- Chạy song song tiết kiệm đúng thời gian của task ngắn hơn (khoảng 110 s, 15% thời gian job) với cùng số token và cùng kết quả. Khoảng 245 s của mỗi job là bộ test đầy đủ trên nhánh tích hợp, phần này song song không rút ngắn được.
- Nhánh của job song song được merge thành [`7c501a4`](https://github.com/dakiquang/qk-harness/commit/7c501a4ea4ca9918af257e5fa60fade7e96e1089), sau khi review chéo tìm ra hai loại quyết định có nguyên nhân khác mà `status` vẫn liệt kê finding, và finding của hợp đồng mà nó bỏ sót.

## Các lần chạy trước đã định hình thiết kế

- Trước khi hợp đồng có vòng sửa và câu dặn "chỉ test điều plan yêu cầu", `csv-export` dừng hai lần ở review hợp đồng với finding có thật, còn `pagination-empty-page` đạt 5/6 vì một test hợp đồng đề không yêu cầu.
- Một lần chạy `csv-export` không hợp đồng dừng ở bước plan: bên plan hiểu "mỗi task tự viết test" là phải tạo file trong lượt chỉ đọc. Chạy lại thì đạt; coi là dao động.
- Một lượt bị dừng bằng SIGTERM được `qk agent run` kết thúc gọn: không còn tiến trình agent hay thư mục tạm.

## Bằng chứng manual Large

Một manual Large sau đó có một completion task đã qua đủ bốn cổng người duyệt và tới [WAF PR #11](https://github.com/dakiquang/waf-upgrade-check/pull/11). Quan sát cũ rằng Large chỉ từng dừng trước cổng contract vì vậy không còn đầy đủ. Đây là bằng chứng đường manual của job đó, không phải delegated operation hay hai task song song; số đo và mặc định phía trên giữ nguyên.

### Pilot metrics hai task

Ngày 2026-11-30, một manual Large riêng tạo [qk-harness PR #11](https://github.com/dakiquang/qk-harness/pull/11), không phải WAF PR phía trên. Hai task triển khai timestamp của lượt và counter về độ đầy đủ của tổng. Đã qua đủ bốn cổng người duyệt, kiểm tra/review từng task và phần tích hợp, oracle hành vi độc lập, cùng CI. Tám lượt gọi model báo USD 0.8493135; đó không phải hoá đơn.

Quan sát độc lập hai lượt build đầu ghi nhận overlap 68,19 giây. Đây là khoảng thời gian gọi `Qk.agent_run`, không phải thời gian inference trên server hay speedup đã đo so với tuần tự. Một job đạt không chứng minh độ lặp lại, chất lượng review tương đương hoặc tỷ lệ lỗi, không giải thích failure build cũ và không backfill timestamp cho pilot delegated trước đó.

## Pilot delegated

[Pilot delegated hai task cô lập](../../evals/reliability-pilot/README.md) đã chạy ngày 2026-11-28 (implementer `omp:openai-codex/gpt-6.1-terra`, reviewer `claude:sonnet`, soft budget USD 15). Lần đầu, [PR #7](https://github.com/dakiquang/qk-harness/pull/7), dừng ở `pr.check` vì test failure-capture của chính harness hỏng trên Python 3.9. Sau khi sửa, [PR #8](https://github.com/dakiquang/qk-harness/pull/8) qua mọi stage với tám lượt model, không vòng sửa, bốn receipt delegated cùng một grant, grader của pilot và CI sản phẩm xanh trên đúng head. Runtime báo USD 0,51 mỗi lần chạy; đó không phải hoá đơn. Một lượt đạt không phải tỷ lệ lỗi đã đo.

## Đo smoke prompt reviewer

Ngày 2026-11-29, ba lượt read-only độc lập dùng `claude:claude-sonnet-5-5`, Claude Code 2.1.332 và qk v0.12.0 (`25032dc`). Prompt lấy nguyên từ `review_run` trong [`harness/capabilities.py`](../../harness/capabilities.py) tại `cff1656`, chỉ thay đường dẫn repo/plan/diff, rồi đi qua cùng route `Qk.agent_run` của bản ghim. Đây là phép đo prompt reviewer, không phải job harness end-to-end; chính `qk-harness eval` từ chối các ca chỉ review. Mỗi ca chạy một lần, không retry hoặc thêm control.

| Ca | Điểm defects của grader nguyên bản | Đối chiếu source riêng, không chấm lại | USD runtime báo |
|---|---|---|---:|
| `bundle-malformed` | 0/3 | Mô tả đúng cả ba target, nhưng trích số dòng vật lý trong file diff thay vì dòng head file | 0.0995875 |
| `waf-bundle-review` | 4/8 | Ba target có căn cứ; grader cộng nhầm `label-name-type` từ finding về `LabelMatchStatement` và `Priority` | 0.424511 |
| `pip-config-review` | 1/3 | Mô tả rõ lỗi unset và null-device; parser reuse mới được nhắc một phần. Null-device được trích ở test file, và giải thích tiếng Việt cũng không khớp regex nội dung tiếng Anh | 0.1892285 |

Tổng runtime báo USD 0.713327, không phải invoice. Events xác nhận Sonnet 5.5; cả ba fixture giữ nguyên, qua `clean` và `no-outside-important`, nhưng cả ba verdict tổng của grader đều thất bại. Các guard đó không chứng minh precision của finding. Replies và grades gốc được giữ; source audit không biến chúng thành kết quả đạt. Artifacts giữ local, chưa đóng gói trong repo này.

Source audit chưa xác lập serious allegation giả bổ sung ở các replies này; đó không phải tỷ lệ false positive đã đo hoặc audit mọi nit. Giữ nguyên defaults. So với qk-run/Opus cũ vẫn inconclusive: khác model và prompt, mỗi ô một quan sát, grader còn các giới hạn trên. So sánh matched, độ lặp lại và tác dụng của các sửa grader/trích dẫn đề xuất vẫn chưa đo.

Các quan sát này có trước chỉ dẫn trích head được làm rõ trong [hướng dẫn](guide.md#các-capability). Chưa có lượt model mới đo việc tuân thủ chỉ dẫn đã sửa. Các lượt chạy dùng qk v0.12.0; qk.lock nay ghim v0.12.1, bản có các sửa grader WAF và pip, và chưa có lượt reviewer nào chạy trên bản ghim đó.

## Chưa đo

- Nhiều lượt delegated Large với agent thật; pilot duy nhất phía trên không phải tỷ lệ lỗi, và chưa có kết luận root cause của failure build cũ.
- Review từng task trên việc có lỗi cài sẵn; các lần chạy hai task phía trên chỉ đo chi phí.
- So sánh reviewer matched và nhiều lượt trên ba bài `runner-review` của qk; phép đo smoke phía trên chưa chứng minh các reviewer tương đương.
