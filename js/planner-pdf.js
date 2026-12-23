(function () {
    async function download(button, options = {}) {
        const studentId = options.studentId;
        const weekStart = options.weekStart || "";
        const params = new URLSearchParams();
        if (studentId !== null && studentId !== undefined && String(studentId).trim() !== "") {
            params.set("student", String(studentId));
        }
        if (weekStart) {
            params.set("week_start", String(weekStart));
        }
        if (options.exam) {
            params.set("exam", String(options.exam));
        }
        if (options.examNote) {
            params.set("exam_note", String(options.examNote).slice(0, 400));
        }
        params.set("_t", String(Date.now()));

        const originalHtml = button ? button.innerHTML : "";
        if (button) {
            button.disabled = true;
            button.textContent = "در حال ساخت PDF…";
        }

        try {
            const response = await fetch(`/api/consultations/study-sessions/export-pdf/?${params.toString()}`, {
                method: "GET",
                credentials: "same-origin",
                cache: "no-store",
            });

            const contentType = (response.headers.get("content-type") || "").toLowerCase();
            if (!response.ok || !contentType.includes("application/pdf")) {
                let detail = "";
                if (contentType.includes("application/json")) {
                    const errJson = await response.json().catch(() => ({}));
                    detail = errJson.detail || "";
                }
                if (!detail) {
                    detail = response.status === 401
                        ? "نشست شما منقضی شده است؛ لطفاً دوباره وارد شوید."
                        : response.status === 403
                            ? "شما اجازه دانلود PDF این برنامه را ندارید."
                            : "ساخت فایل PDF برنامه هفتگی انجام نشد. لطفاً دوباره تلاش کنید.";
                }
                throw new Error(detail);
            }

            const blob = await response.blob();
            if (!blob || blob.size < 100) {
                throw new Error("فایل PDF تولیدشده معتبر نیست.");
            }

            let filename = weekStart ? `weekly-plan-${weekStart}.pdf` : "weekly-plan.pdf";
            const disp = response.headers.get("content-disposition") || "";
            const utfMatch = disp.match(/filename\*=UTF-8''([^;]+)/i);
            const asciiMatch = disp.match(/filename="([^"]+)"/i);
            if (utfMatch && utfMatch[1]) {
                try {
                    filename = decodeURIComponent(utfMatch[1]);
                } catch {}
            } else if (asciiMatch && asciiMatch[1]) {
                filename = asciiMatch[1];
            }

            const objectUrl = URL.createObjectURL(blob);
            const anchor = document.createElement("a");
            anchor.href = objectUrl;
            anchor.download = filename;
            anchor.style.display = "none";
            document.body.appendChild(anchor);
            anchor.click();
            setTimeout(() => {
                anchor.remove();
                URL.revokeObjectURL(objectUrl);
            }, 1500);
        } catch (err) {
            alert(err?.message || "خطا در دانلود PDF برنامه هفتگی.");
        } finally {
            if (button) {
                button.disabled = false;
                button.innerHTML = originalHtml;
            }
        }
    }

    window.PayehPlannerPdf = { download };
})();
