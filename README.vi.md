# qk-harness

[English](README.md) · [Hướng dẫn](docs/vi/guide.md) · [Số đo](docs/vi/measurements.md) · [Changelog](CHANGELOG.md)

Một agent harness cá nhân. Nó chạy một việc có nhiều task trên nền [qk](https://github.com/dakiquang/qk): hợp đồng được viết và review trước khi build, mỗi task một worktree (chạy hai task cùng lúc), gộp vào một nhánh, review bởi một họ model khác, mỗi task và phần tích hợp tối đa một vòng sửa, và một pull request. Harness không bao giờ merge; người merge.

qk-harness phụ thuộc qk một chiều. Nó chỉ dùng [hợp đồng CLI](https://github.com/dakiquang/qk/blob/v0.12.1/docs/vi/cli-contract.md) có phiên bản của qk, không import module Python của qk, và chạy bản qk khoá trong [`qk.lock`](qk.lock), không phải bản cài trên máy.

Việc chỉ có một task thì dùng `qk-run` của qk: rẻ và nhanh hơn. Harness dành cho việc tách được thành nhiều task build song song.

## Cách hoạt động

Một job Medium, loại mặc định. Job Large dừng thêm để duyệt sau hợp đồng, sau build và sau tích hợp; `--no-contract` bỏ bước hợp đồng, và mỗi task có một vòng sửa riêng trước khi người quyết, giống nhánh tích hợp. Khi review hợp đồng vẫn không đạt sau lần sửa duy nhất, người sửa và commit hợp đồng rồi chạy `contract.review` lại, hoặc chấp nhận các finding còn lại bằng `qk-harness accept-contract JOB --reason TEXT`; khi đó job đi tiếp tới bước kiểm đỏ như thể review đã đạt, và một lượt `contract.review` mới xoá việc chấp nhận. [Hướng dẫn](docs/vi/guide.md) giải thích từng capability.

```mermaid
flowchart TB
    start(["qk-harness start --task"]) --> plan["plan.write<br/>plan chỉ đọc: qk-verify và các task sở hữu đường dẫn riêng"]
    plan --> gate{{"Người duyệt plan"}}
    gate --> contract["contract.write<br/>test định nghĩa thế nào là xong"]
    contract --> creview{"contract.review<br/>bởi model họ khác"}
    creview -- "có finding, lần đầu" --> cfix["contract.write --fix<br/>một lần sửa"]
    cfix --> creview
    creview -- "vẫn không đạt sau lần sửa" --> cedit{{"Người quyết<br/>sửa hợp đồng, hoặc accept-contract"}}
    cedit -- "sửa và commit hợp đồng, rồi contract.review lại" --> creview
    creview -- "đạt" --> red{"verify.run --expect-red<br/>hợp đồng có fail trước không?"}
    cedit -- "accept-contract JOB --reason TEXT" --> red
    red -- "đã pass sẵn" --> cabort(["Hợp đồng không chứng minh được gì<br/>người huỷ job"])
    red -- "fail" --> buildA & buildB
    subgraph tasks ["Hai task cùng lúc"]
        buildA["build.run task A"] --> checkA{"verify.run<br/>review.run A khi có --task-review"}
        buildB["build.run task B"] --> checkB{"verify.run<br/>review.run B khi có --task-review"}
        checkA -- "hỏng: build.run A --fix, một lần" --> buildA
        checkB -- "hỏng: build.run B --fix, một lần" --> buildB
    end
    checkA -- "vẫn hỏng sau vòng sửa" --> decide
    checkB -- "vẫn hỏng sau vòng sửa" --> decide
    checkA & checkB -- "xanh" --> integ["integrate.run<br/>merge đúng các commit đã kiểm vào qk/slug"]
    integ --> icheck{"verify.run, review.run<br/>nhánh tích hợp"}
    icheck -- "xanh" --> pr["pr.open<br/>push, một pull request"]
    icheck -- "check hỏng, hoặc finding có file và dòng" --> fix["build.run --fix<br/>một vòng"]
    fix --> icheck
    icheck -- "vẫn hỏng sau vòng sửa" --> decide{{"Người quyết<br/>grant-fix hoặc abort"}}
    pr --> merge(["Người review và merge"])
```

## Cài

Cần Python 3.9+, `git`, `gh` (để mở pull request) và các runtime bạn dùng (`codex`, `claude` hoặc `omp`). Không cần gói Python nào.

```bash
git clone --branch v0.2.2 --single-branch https://github.com/dakiquang/qk-harness.git ~/src/qk-harness
mkdir -p ~/.local/bin
ln -s ~/src/qk-harness/bin/qk-harness ~/.local/bin/qk-harness
qk-harness doctor
```

`doctor` tải tag qk ghi trong `qk.lock` vào thư mục trạng thái, kiểm tag vẫn trỏ đúng commit đã khoá, và kiểm phiên bản hợp đồng của qk. Dùng tên link chưa ai dùng, và đưa `~/.local/bin` vào `PATH`. Không tạo link thì chạy `python3 -m harness` trong thư mục clone cũng được.

Cách này ghim release v0.2.2, không tự cập nhật. Với clone hiện có và **sạch**, cập nhật tag mà không cần
tạo lại symlink:

```bash
git -C ~/src/qk-harness fetch origin --tags
git -C ~/src/qk-harness checkout --detach v0.2.2
qk-harness --version
qk-harness doctor
```

Nếu clone có sửa đổi local, giữ nguyên và dùng một clone release sạch khác; chỉ trỏ symlink sang clone đó
sau khi kiểm chứng. Không force checkout hoặc tự stash. `main` là code đang phát triển, không phải bản
release cố định.

## Bắt đầu nhanh

```bash
qk-harness start --repo ~/src/project --task "Thêm xuất CSV và nút xuất"
qk-harness run JOB          # viết plan rồi dừng chờ bạn
qk-harness approve JOB plan
qk-harness run JOB          # hợp đồng, các task, tích hợp, review, pull request
qk-harness status JOB
qk-harness status --line    # mọi job chưa xong, mỗi job một dòng
```

Qua đêm, `qk-harness run JOB --until 07:00` chờ hạn mức mở lại thay vì dừng. Khi task đã dùng hết vòng sửa duy nhất, `qk-harness grant-fix JOB TASK` cho nó thêm một vòng; xem [các lệnh hằng ngày](docs/vi/guide.md#chạy-và-chạy-tiếp).

`run` dừng ở mỗi cổng, ở bước bị chặn, và khi cần người quyết; `status` và mọi câu trả lời đều nêu bước tiếp theo. [Hướng dẫn](docs/vi/guide.md) giải thích từng capability, các cổng, tuỳ chọn và giới hạn.

### Một lần cấp quyền ban đầu

Với job tự chạy, `authorize JOB --path ... --budget-usd ... --turn-estimate-usd ... --gh-user ...` cấp rõ scope, soft budget và quyền mở PR draft của đúng job. Chạy `run JOB` trong Terminal độc lập; runner đi tiếp các cổng dưới actor `delegated`, giữ mọi kiểm tra kỹ thuật và chờ CI của head đã publish. Manual vẫn mặc định; merge luôn do người. Xem [ủy quyền một job](docs/vi/guide.md#ủy-quyền-một-job) để biết lệnh đầy đủ, resume/revoke, unknown cost và giới hạn. Đây không phải hard cap hay OS sandbox.


## Trạng thái

Phiên bản 0.2.2. Unit test dùng một qk giả; số đo eval với agent thật có ở [số đo](docs/vi/measurements.md). [Pilot metrics manual Large hai task #11](https://github.com/dakiquang/qk-harness/pull/11) đã qua đủ bốn cổng người duyệt, kiểm tra/review từng task và phần tích hợp, cùng CI. [Pilot delegated hai task cô lập](evals/reliability-pilot/README.md) cũng đã đạt một lần sau khi sửa test Python 3.9 ([pilot delegated](docs/vi/measurements.md#pilot-delegated)).

Các lượt riêng lẻ này không phải tỷ lệ lỗi đã đo hoặc bằng chứng chất lượng review tương đương, và không chứng minh failure build cũ chưa rõ nguyên nhân đã được sửa. Lượt tiếp theo vẫn cần quyền chi tiền và remote writes riêng. Giữ nguyên cổng manual. Mỗi task chỉ được review khi job bắt đầu với `--task-review` (job tạo trước khi có tùy chọn này vẫn review từng task); nhánh tích hợp luôn được review. Delegation là opt-in, cần `--task-review`, không cấp quyền merge hoặc release.

## Test

```bash
python3 -m unittest discover -s tests
```

Test dùng một qk giả (`tests/fake_qk.py`) và một agent theo kịch bản (`tests/fake_agent.py`); không cần mạng và không chạy agent thật.

Xem [lỗi và bước bị ngắt](docs/vi/guide.md#lỗi-và-bước-bị-ngắt) để tìm failure capsule còn giữ và cấu hình thư mục test artifact tùy chọn.

## Giấy phép

MIT; xem [LICENSE](LICENSE).
