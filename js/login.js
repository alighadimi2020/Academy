document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("payeh-login-form");
    if (!form) return;

    const phoneInput = document.getElementById("payeh-login-phone");
    const passwordInput = document.getElementById("payeh-login-password");
    const passwordToggle = document.getElementById("payeh-login-password-toggle");
    const phoneError = document.getElementById("payeh-login-phone-error");
    const passwordError = document.getElementById("payeh-login-password-error");
    const message = document.getElementById("payeh-login-message");
    const apiBase = `${window.location.origin}/api/auth/`;
    const digits = (value) => String(value || "")
        .replace(/[۰-۹]/g, (digit) => String("۰۱۲۳۴۵۶۷۸۹".indexOf(digit)))
        .replace(/[٠-٩]/g, (digit) => String("٠١٢٣٤٥٦٧٨٩".indexOf(digit)));
    const toFa = (num) => String(num).replace(/[0-9]/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);

    const normalizePhoneInput = () => {
        if (!phoneInput) return;
        const start = phoneInput.selectionStart;
        const end = phoneInput.selectionEnd;
        const originalValue = phoneInput.value;
        const normalizedValue = digits(originalValue);

        if (originalValue !== normalizedValue) {
            phoneInput.value = normalizedValue;
            if (start !== null) {
                const normalizedStart = digits(originalValue.slice(0, start)).length;
                const normalizedEnd = digits(originalValue.slice(0, end)).length;
                phoneInput.setSelectionRange(normalizedStart, normalizedEnd);
            }
        }
    };
    phoneInput.addEventListener("input", normalizePhoneInput);
    phoneInput.addEventListener("paste", () => setTimeout(normalizePhoneInput, 0));

    const urlParams = new URLSearchParams(window.location.search);
    const isLoggedOut = urlParams.has("logged_out");

    if (isLoggedOut) {
        if (message) {
            message.textContent = "با موفقیت از حساب کاربری خارج شدید.";
            message.className = "payeh-login__message is-success";
        }
    } else {
        fetch(`${apiBase}me/?_t=${Date.now()}`, { credentials: "include", cache: "no-store" })
            .then(r => r.ok ? r.json() : null)
            .then(user => {
                if (user && user.role) {
                    const destinations = {
                        student: "student.html",
                        consultant: "consultant.html",
                        instructor: "student.html",
                        admin: "manager.html",
                        manager: "manager.html",
                        applicant: "consultant-register.html#status",
                    };
                    window.location.assign(destinations[user.role] || "manager.html");
                }
            }).catch(() => {});
    }

    const clearErrors = () => {
        phoneError.textContent = "";
        passwordError.textContent = "";
        phoneInput.closest(".payeh-login__field")?.classList.remove("is-error");
        passwordInput.closest(".payeh-login__field")?.classList.remove("is-error");
        message.textContent = "";
        message.className = "payeh-login__message";
    };

    const postJson = async (url, payload) => {
        const csrfResponse = await fetch(`${apiBase}csrf/?_t=${Date.now()}`, { credentials: "include", cache: "no-store" });
        const csrfData = await csrfResponse.json().catch(() => ({}));
        const response = await fetch(url, {
            method: "POST",
            credentials: "include",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfData.csrfToken || "",
            },
            body: JSON.stringify(payload),
        });
        const text = await response.text();
        let data = {};
        try { data = JSON.parse(text); } catch {}
        return { response, data };
    };

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        clearErrors();
        const rawIdentifier = phoneInput.value.trim();
        const isEmail = rawIdentifier.includes("@");
        const normalizedDigits = digits(rawIdentifier);
        const isPhone = /^09\d{9}$/.test(normalizedDigits);
        const identifier = isEmail ? rawIdentifier.toLowerCase() : normalizedDigits;
        const password = passwordInput.value;
        let valid = true;

        if (isEmail) {
            if (!identifier.includes(".") || identifier.length < 5) {
                phoneError.textContent = "آدرس ایمیل معتبر وارد کنید.";
                phoneInput.closest(".payeh-login__field")?.classList.add("is-error");
                valid = false;
            }
        } else if (isPhone || identifier.length >= 3) {
            valid = true;
        } else {
            phoneError.textContent = "نام کاربری، شماره موبایل یا ایمیل معتبر وارد کنید.";
            phoneInput.closest(".payeh-login__field")?.classList.add("is-error");
            valid = false;
        }
        if (!password) {
            passwordError.textContent = "رمز عبور را وارد کنید.";
            passwordInput.closest(".payeh-login__field")?.classList.add("is-error");
            valid = false;
        }
        if (!valid) return;

        const button = form.querySelector('[type="submit"]');
        const originalText = button.textContent;
        button.disabled = true;
        button.classList.add("is-loading");
        button.textContent = "در حال ورود...";

        try {
            const { response, data: result } = await postJson(`${apiBase}login/`, {
                phone: identifier,
                password,
                remember: document.getElementById("payeh-login-remember")?.checked || false,
            });

            if (!response.ok) {
                if (response.status === 403) {
                    throw new Error("نشست امنیتی منقضی شده بود؛ لطفاً دوباره دکمه ورود را بزنید.");
                }
                if (response.status === 429) {
                    throw new Error(result.detail || "تعداد تلاش‌های ورود بیش از حد مجاز بوده است. لطفاً کمی بعد تلاش کنید.");
                }
                throw new Error(result.detail || "نام کاربری، شماره موبایل یا رمز عبور نادرست است.");
            }

            message.textContent = result.detail;
            message.classList.add("is-success");
            const destinations = {
                student: "student.html",
                consultant: "consultant.html",
                instructor: "student.html",
                admin: "manager.html",
                manager: "manager.html",
                applicant: "consultant-register.html#status",
            };
            window.location.assign(destinations[result.role] || "index.html");
        } catch (requestError) {
            message.textContent = requestError.message || "خطا در برقراری ارتباط؛ لطفاً دوباره تلاش کنید.";
            message.classList.add("is-error");
        } finally {
            button.disabled = false;
            button.classList.remove("is-loading");
            button.textContent = originalText;
        }
    });

    // SMS Password Reset Flow
    const openResetBtn = document.getElementById("payeh-open-reset");
    const closeResetBtn = document.getElementById("payeh-close-reset");
    const resetPanel = document.getElementById("payeh-reset-panel");
    const resetStepPhone = document.getElementById("reset-step-phone");
    const resetStepVerify = document.getElementById("reset-step-verify");
    const resetStepConfirm = document.getElementById("reset-step-confirm");
    const resetPhoneInput = document.getElementById("reset-phone");
    const resetCodeInput = document.getElementById("reset-code");
    const resetWebsiteInput = document.getElementById("reset-website");
    const resetNewPass = document.getElementById("reset-new-password");
    const resetNewPassConfirm = document.getElementById("reset-new-password-confirm");
    const resetSendOtpBtn = document.getElementById("reset-send-otp");
    const resetVerifyOtpBtn = document.getElementById("reset-verify-otp");
    const resetConfirmBtn = document.getElementById("reset-confirm-btn");
    const resetResendBtn = document.getElementById("reset-resend");
    const resetResendTimer = document.getElementById("reset-resend-timer");
    const resetMessage = document.getElementById("reset-message");
    const pageTitle = document.querySelector(".payeh-login__title");
    const pageDesc = document.querySelector(".payeh-login__description");

    let resetGuard = "";
    let resetTimerHandle = null;

    const setResetMsg = (text = "", kind = "") => {
        if (!resetMessage) return;
        resetMessage.textContent = text;
        resetMessage.className = `payeh-login__message${kind ? ` is-${kind}` : ""}`;
    };

    const fetchResetGuard = async () => {
        try {
            const res = await fetch(`${apiBase}register/guard/?_t=${Date.now()}`, { credentials: "include", cache: "no-store" });
            if (res.ok) {
                const data = await res.json();
                if (data.guard) resetGuard = data.guard;
            }
        } catch {}
    };

    const startResetCountdown = (seconds = 120) => {
        if (resetTimerHandle) clearInterval(resetTimerHandle);
        let rem = Math.max(0, Math.floor(seconds));
        const render = () => {
            if (!resetResendBtn || !resetResendTimer) return;
            if (rem <= 0) {
                resetResendBtn.disabled = false;
                resetResendBtn.style.opacity = "1";
                resetResendTimer.textContent = "کد دریافت نشد؟ ارسال مجدد را بزنید.";
                if (resetTimerHandle) {
                    clearInterval(resetTimerHandle);
                    resetTimerHandle = null;
                }
            } else {
                resetResendBtn.disabled = true;
                resetResendBtn.style.opacity = "0.5";
                resetResendTimer.textContent = `امکان ارسال مجدد تا ${toFa(rem)} ثانیه دیگر`;
            }
        };
        render();
        if (rem > 0) {
            resetTimerHandle = setInterval(() => {
                rem -= 1;
                render();
            }, 1000);
        }
    };

    const showResetStep = (stepName) => {
        if (resetStepPhone) resetStepPhone.hidden = stepName !== "phone";
        if (resetStepVerify) resetStepVerify.hidden = stepName !== "verify";
        if (resetStepConfirm) resetStepConfirm.hidden = stepName !== "confirm";
    };

    [resetPhoneInput, resetCodeInput].forEach((inp) => {
        inp?.addEventListener("input", () => {
            inp.value = digits(inp.value).replace(/[^0-9]/g, "");
        });
    });

    openResetBtn?.addEventListener("click", () => {
        form.hidden = true;
        if (resetPanel) resetPanel.hidden = false;
        showResetStep("phone");
        setResetMsg();
        if (pageTitle) pageTitle.textContent = "بازیابی رمز عبور";
        if (pageDesc) pageDesc.textContent = "شماره موبایل خود را برای دریافت کد بازیابی پیامکی وارد کنید.";
        if (resetPhoneInput && /^09\d{9}$/.test(digits(phoneInput.value.trim()))) {
            resetPhoneInput.value = digits(phoneInput.value.trim());
        }
        fetchResetGuard();
    });

    closeResetBtn?.addEventListener("click", () => {
        if (resetPanel) resetPanel.hidden = true;
        form.hidden = false;
        setResetMsg();
        if (pageTitle) pageTitle.textContent = "ورود به حساب کاربری";
        if (pageDesc) pageDesc.textContent = "برای ادامه مسیر تحصیلی خود وارد حساب کاربری شوید.";
    });

    resetSendOtpBtn?.addEventListener("click", async () => {
        setResetMsg();
        const phone = digits(resetPhoneInput?.value.trim() || "");
        if (!/^09\d{9}$/.test(phone)) {
            setResetMsg("شماره موبایل باید ۱۱ رقم و با ۰۹ شروع شود.", "error");
            return;
        }
        resetSendOtpBtn.disabled = true;
        try {
            if (!resetGuard) await fetchResetGuard();
            const currentResetGuard = resetGuard;
            resetGuard = "";
            const { response, data } = await postJson(`${apiBase}password-reset/start/`, {
                phone,
                signup_guard: currentResetGuard,
                website: resetWebsiteInput ? resetWebsiteInput.value : "",
            });
            if (data.guard) resetGuard = data.guard;
            if (!response.ok) {
                let fallback = "ارسال کد انجام نشد. لطفاً اطلاعات را بررسی و دوباره تلاش کنید.";
                if (response.status === 404) {
                    fallback = "حساب فعالی با این شماره موبایل پیدا نشد. ابتدا باید در سامانه ثبت‌نام کنید.";
                } else if (response.status === 403) {
                    fallback = "امکان بازیابی رمز پیامکی برای این حساب یا نشست فعال نیست.";
                } else if (response.status === 429) {
                    fallback = "تعداد درخواست‌های بازیابی رمز بیش از حد مجاز است؛ لطفاً حداقل ۲ دقیقه دیگر صبر کنید.";
                }
                setResetMsg(data.detail || fallback, "error");
                if (!resetGuard) fetchResetGuard();
                return;
            }
            resetGuard = "";
            showResetStep("verify");
            startResetCountdown(data.cooldown_seconds || 120);
            setResetMsg(data.detail || "کد بازیابی پیامک شد.", "success");
        } catch {
            setResetMsg("خطا در ارتباط با سرور.", "error");
        } finally {
            resetSendOtpBtn.disabled = false;
        }
    });

    resetResendBtn?.addEventListener("click", async () => {
        setResetMsg();
        resetResendBtn.disabled = true;
        try {
            const { response, data } = await postJson(`${apiBase}password-reset/resend/`, {});
            if (!response.ok) {
                const fallback = response.status === 429
                    ? "تا پایان زمان ۲ دقیقه یا سقف روزانه، امکان ارسال مجدد کد وجود ندارد."
                    : response.status === 404
                        ? "نشست بازیابی رمز یافت نشد یا منقضی شده است."
                        : "ارسال مجدد کد انجام نشد.";
                setResetMsg(data.detail || fallback, "error");
                if (data.remaining_seconds) startResetCountdown(data.remaining_seconds);
                else resetResendBtn.disabled = false;
                return;
            }
            startResetCountdown(data.cooldown_seconds || 120);
            setResetMsg(data.detail || "کد بازیابی جدید ارسال شد.", "success");
        } catch {
            setResetMsg("خطا در ارتباط با سرور.", "error");
            resetResendBtn.disabled = false;
        }
    });

    resetVerifyOtpBtn?.addEventListener("click", async () => {
        setResetMsg();
        const code = digits(resetCodeInput?.value.trim() || "");
        if (!/^\d{6}$/.test(code)) {
            setResetMsg("کد بازیابی ۶ رقمی را کامل وارد کنید.", "error");
            return;
        }
        resetVerifyOtpBtn.disabled = true;
        try {
            const { response, data } = await postJson(`${apiBase}password-reset/verify/`, { code });
            if (!response.ok) {
                const fallback = response.status === 429
                    ? "تعداد تلاش‌های اشتباه به حد مجاز رسید؛ لطفاً کد جدید دریافت کنید."
                    : response.status === 404
                        ? "نشست بازیابی رمز یافت نشد یا منقضی شده است."
                        : "کد بازیابی نادرست یا منقضی شده است.";
                setResetMsg(data.detail || fallback, "error");
                return;
            }
            showResetStep("confirm");
            setResetMsg(data.detail || "کد تایید شد؛ رمز جدید را وارد کنید.", "success");
        } catch {
            setResetMsg("خطا در ارتباط با سرور.", "error");
        } finally {
            resetVerifyOtpBtn.disabled = false;
        }
    });

    resetConfirmBtn?.addEventListener("click", async () => {
        setResetMsg();
        const newPassword = resetNewPass?.value || "";
        const newPasswordConfirm = resetNewPassConfirm?.value || "";
        if (newPassword.length < 8 || /^\d+$/.test(newPassword)) {
            setResetMsg("رمز عبور جدید باید حداقل ۸ کاراکتر و ترکیبی از حروف و عدد باشد.", "error");
            return;
        }
        if (newPassword !== newPasswordConfirm) {
            setResetMsg("تکرار رمز عبور جدید یکسان نیست.", "error");
            return;
        }
        resetConfirmBtn.disabled = true;
        try {
            const { response, data } = await postJson(`${apiBase}password-reset/confirm/`, {
                new_password: newPassword,
                new_password_confirm: newPasswordConfirm,
            });
            if (!response.ok) {
                const fallback = response.status === 403
                    ? "بازیابی رمز عبور برای این نقش غیرفعال است."
                    : "تغییر رمز عبور انجام نشد؛ رمز باید قوی و غیرتکراری باشد.";
                setResetMsg(data.detail || fallback, "error");
                return;
            }
            if (resetPanel) resetPanel.hidden = true;
            form.hidden = false;
            if (pageTitle) pageTitle.textContent = "ورود به حساب کاربری";
            if (pageDesc) pageDesc.textContent = "برای ادامه مسیر تحصیلی خود وارد حساب کاربری شوید.";
            if (message) {
                message.textContent = data.detail || "رمز عبور با موفقیت تغییر یافت. اکنون وارد شوید.";
                message.className = "payeh-login__message is-success";
            }
            if (resetPhoneInput?.value) phoneInput.value = resetPhoneInput.value;
            passwordInput.value = "";
        } catch {
            setResetMsg("خطا در ارتباط با سرور.", "error");
        } finally {
            resetConfirmBtn.disabled = false;
        }
    });
});
