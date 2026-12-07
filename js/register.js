document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("signup-form");
    if (!form) return;

    const API = `${window.location.origin}/api/auth/register/`;
    const steps = [...document.querySelectorAll(".payeh-signup__step")];
    const message = document.getElementById("signup-message");
    const progress = document.getElementById("signup-progress");
    const title = document.getElementById("signup-title");
    const description = document.getElementById("signup-description");
    const stepLabel = document.getElementById("signup-step-label");
    const phoneBadge = document.getElementById("signup-phone-badge");
    const editPhoneBtn = document.getElementById("signup-edit-phone");
    const backBtn = document.getElementById("signup-back");
    const nextBtn = document.getElementById("signup-next");
    const submitBtn = document.getElementById("signup-submit");
    const resendBtn = document.getElementById("signup-resend");
    const resendTimerEl = document.getElementById("signup-resend-timer");
    const passwordInput = document.getElementById("signup-password");
    const passwordConfirmInput = document.getElementById("signup-password-confirm");
    const passwordToggle = document.getElementById("signup-password-toggle");
    const websiteInput = document.getElementById("signup-website");

    let currentStep = 1;
    let registeredPhone = "";
    let signupGuard = "";
    let csrfToken = "";
    let countdownHandle = null;

    // If already logged in, redirect immediately to dashboard
    fetch(`${window.location.origin}/api/auth/me/?_t=${Date.now()}`, { credentials: "include", cache: "no-store" })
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
                window.location.assign(destinations[user.role] || "student.html");
            }
        }).catch(() => {});

    const fetchGuard = async () => {
        try {
            const res = await fetch(`${API}guard/?_t=${Date.now()}`, { credentials: "include", cache: "no-store" });
            if (res.ok) {
                const data = await res.json();
                if (data.guard) signupGuard = data.guard;
                if (data.csrfToken) csrfToken = data.csrfToken;
            }
        } catch {}
    };
    fetchGuard();

    passwordToggle?.addEventListener("click", () => {
        if (!passwordInput) return;
        const visible = passwordInput.type === "password";
        passwordInput.type = visible ? "text" : "password";
        if (passwordConfirmInput) passwordConfirmInput.type = visible ? "text" : "password";
        passwordToggle.classList.toggle("is-visible", visible);
    });

    const digits = (value) => String(value || "")
        .replace(/[۰-۹]/g, (digit) => String("۰۱۲۳۴۵۶۷۸۹".indexOf(digit)))
        .replace(/[٠-٩]/g, (digit) => String("٠١٢٣٤٥٦٧٨٩".indexOf(digit)));

    const toFa = (num) => String(num).replace(/[0-9]/g, (d) => "۰۱۲۳۴۵۶۷۸۹"[Number(d)]);

    const attachNumericConverter = (input, maxLength = null) => {
        if (!input) return;
        const normalize = () => {
            const start = input.selectionStart;
            const raw = input.value;
            let converted = digits(raw).replace(/[^0-9]/g, "");
            if (maxLength && converted.length > maxLength) {
                converted = converted.slice(0, maxLength);
            }
            if (raw !== converted) {
                let newCursor = converted.length;
                if (start !== null) {
                    const before = digits(raw.slice(0, start)).replace(/[^0-9]/g, "");
                    newCursor = Math.min(before.length, converted.length);
                }
                input.value = converted;
                if (start !== null) {
                    input.setSelectionRange(newCursor, newCursor);
                }
            }
        };
        input.addEventListener("input", normalize);
        input.addEventListener("paste", () => setTimeout(normalize, 0));
    };

    document.querySelectorAll('input[type="tel"], input[inputmode="numeric"], .en-digits').forEach((input) => {
        const max = input.getAttribute("maxlength") ? parseInt(input.getAttribute("maxlength"), 10) : null;
        attachNumericConverter(input, max);
    });

    const setMessage = (text = "", kind = "") => {
        message.textContent = text;
        message.className = `payeh-login__message${kind ? ` is-${kind}` : ""}`;
    };

    const clearErrors = () => {
        document.querySelectorAll("[data-error]").forEach((err) => { err.textContent = ""; });
        document.querySelectorAll(".payeh-login__field.is-error").forEach((field) => field.classList.remove("is-error"));
        setMessage();
    };

    const error = (name, text) => {
        const target = document.querySelector(`[data-error="${name}"]`);
        if (target) {
            target.textContent = text;
            target.closest(".payeh-login__field")?.classList.add("is-error");
        }
    };

    const startResendCountdown = (seconds = 120) => {
        if (countdownHandle) clearInterval(countdownHandle);
        let rem = Math.max(0, Math.floor(seconds));
        const render = () => {
            if (!resendBtn || !resendTimerEl) return;
            if (rem <= 0) {
                resendBtn.disabled = false;
                resendBtn.style.opacity = "1";
                resendTimerEl.textContent = "کد دریافت نشد؟ می‌توانید دوباره درخواست دهید.";
                if (countdownHandle) {
                    clearInterval(countdownHandle);
                    countdownHandle = null;
                }
            } else {
                resendBtn.disabled = true;
                resendBtn.style.opacity = "0.5";
                resendTimerEl.textContent = `امکان ارسال مجدد تا ${toFa(rem)} ثانیه دیگر`;
            }
        };
        render();
        if (rem > 0) {
            countdownHandle = setInterval(() => {
                rem -= 1;
                render();
            }, 1000);
        }
    };

    const showStep = (step) => {
        currentStep = step;
        steps.forEach((section) => { section.hidden = Number(section.dataset.step) !== step; });
        if (progress) progress.style.width = step === 1 ? "50%" : "100%";
        if (stepLabel) stepLabel.textContent = `مرحله ${step} از ۲`;
        if (title) title.textContent = step === 1 ? "ساخت حساب کاربری" : "احراز هویت پیامکی";
        if (description) description.textContent = step === 1 ? "اطلاعات حساب و شماره موبایل خود را برای دریافت کد تایید پیامکی وارد کنید." : `کد تایید ۶ رقمی به شماره ${registeredPhone} پیامک شد.`;
        clearErrors();
        if (step === 1 && !signupGuard) fetchGuard();
        window.scrollTo({ top: 0, behavior: "smooth" });
    };

    const setLoading = (button, loading, text) => {
        if (!button) return;
        button.disabled = loading;
        button.classList.toggle("is-loading", loading);
        if (loading) button.dataset.originalText = button.textContent;
        button.textContent = loading ? text : (button.dataset.originalText || text);
    };

    const post = async (url, body) => {
        if (!csrfToken) {
            const csrfRes = await fetch(`/api/auth/csrf/?_t=${Date.now()}`, { credentials: "include", cache: "no-store" }).catch(() => null);
            const csrfData = csrfRes && csrfRes.ok ? await csrfRes.json().catch(() => ({})) : {};
            csrfToken = csrfData.csrfToken || "";
        }
        const response = await fetch(url, {
            method: "POST",
            credentials: "include",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfToken,
            },
            body: JSON.stringify(body),
        });
        const text = await response.text();
        let data = {};
        try { data = JSON.parse(text); } catch {}
        if (data.guard) signupGuard = data.guard;
        if (!response.ok) {
            let fallbackMsg = "درخواست معتبر نیست یا منقضی شده است؛ لطفاً اطلاعات را بررسی و دوباره تلاش کنید.";
            if (response.status === 403 && !data.detail) {
                csrfToken = "";
                fallbackMsg = "نشست امنیتی منقضی شده بود؛ لطفاً دوباره تلاش کنید یا صفحه را تازه کنید.";
            } else if (response.status === 429 && !data.detail) {
                fallbackMsg = "تعداد درخواست‌ها بیش از حد مجاز است؛ لطفاً کمی بعد دوباره تلاش کنید.";
            }
            const err = new Error(data.detail || fallbackMsg);
            err.data = data;
            err.status = response.status;
            throw err;
        }
        return data;
    };

    const handleStep1Submit = async () => {
        clearErrors();
        const fullNameInput = document.getElementById("signup-full-name");
        const phoneInput = document.getElementById("signup-phone");
        const fullName = fullNameInput ? fullNameInput.value.trim() : "";
        const phone = phoneInput ? digits(phoneInput.value.trim()) : "";
        const password = passwordInput ? passwordInput.value : "";
        const passwordConfirm = passwordConfirmInput ? passwordConfirmInput.value : "";
        const website = websiteInput ? websiteInput.value : "";

        let valid = true;
        if (!fullName) { error("full_name", "نام و نام خانوادگی را وارد کنید."); valid = false; }
        else if (fullName.length > 100) { error("full_name", "حداکثر ۱۰۰ کاراکتر وارد کنید."); valid = false; }

        if (!phone) { error("phone", "شماره موبایل را وارد کنید."); valid = false; }
        else if (!/^09\d{9}$/.test(phone)) { error("phone", "شماره موبایل باید ۱۱ رقم و با ۰۹ شروع شود."); valid = false; }

        if (!password || password.length < 8) { error("password", "رمز عبور باید حداقل ۸ کاراکتر باشد."); valid = false; }
        else if (/^\d+$/.test(password)) { error("password", "رمز عبور نمی‌تواند فقط عدد باشد؛ از ترکیب حروف و عدد استفاده کنید."); valid = false; }

        if (password !== passwordConfirm) { error("password_confirm", "تکرار رمز عبور با رمز عبور یکسان نیست."); valid = false; }

        if (!valid) return;

        setLoading(nextBtn, true, "در حال ارسال کد تایید...");
        try {
            if (!signupGuard) await fetchGuard();
            registeredPhone = phone;
            const currentGuard = signupGuard;
            signupGuard = "";
            const resData = await post(API, {
                full_name: fullName,
                phone,
                password,
                password_confirm: passwordConfirm,
                signup_guard: currentGuard,
                website,
            });

            if (phoneBadge) phoneBadge.textContent = phone;
            showStep(2);
            startResendCountdown(resData.cooldown_seconds || 120);
            setMessage(resData.detail || "کد تایید ۶ رقمی به شماره شما پیامک شد.", "success");
            const codeInput = document.getElementById("signup-code");
            if (codeInput) {
                codeInput.value = "";
                codeInput.focus();
            }
        } catch (reqError) {
            setMessage(reqError.message, "error");
            if (!signupGuard) fetchGuard();
        } finally {
            setLoading(nextBtn, false, "دریافت کد تایید پیامکی");
        }
    };

    if (nextBtn) nextBtn.addEventListener("click", handleStep1Submit);
    if (editPhoneBtn) editPhoneBtn.addEventListener("click", () => { showStep(1); fetchGuard(); });
    if (backBtn) backBtn.addEventListener("click", () => { showStep(1); fetchGuard(); });

    if (resendBtn) {
        resendBtn.addEventListener("click", async () => {
            clearErrors();
            resendBtn.disabled = true;
            try {
                const resData = await post(`${API}resend/`, {});
                startResendCountdown(resData.cooldown_seconds || 120);
                setMessage(resData.detail || "کد تایید جدید ارسال شد.", "success");
            } catch (reqError) {
                setMessage(reqError.message, "error");
                if (reqError.data && reqError.data.remaining_seconds) {
                    startResendCountdown(reqError.data.remaining_seconds);
                } else {
                    resendBtn.disabled = false;
                }
            }
        });
    }

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        clearErrors();

        if (currentStep === 1) {
            await handleStep1Submit();
            return;
        }

        if (currentStep === 2) {
            const codeInput = document.getElementById("signup-code");
            const code = codeInput ? digits(codeInput.value.trim()) : "";
            if (!/^\d{6}$/.test(code)) {
                error("code", "لطفاً کد تایید ۶ رقمی پیامک‌شده را کامل وارد کنید.");
                return;
            }

            setLoading(submitBtn, true, "در حال بررسی کد و ورود...");
            try {
                const resData = await post(`${API}verify/`, { phone: registeredPhone, code });
                setMessage(resData.detail || "ثبت‌نام با موفقیت انجام شد. در حال انتقال به پنل...", "success");
                submitBtn.disabled = true;
                setTimeout(() => {
                    window.location.assign(resData.redirect_url || "student.html#profile");
                }, 700);
            } catch (reqError) {
                setMessage(reqError.message, "error");
                setLoading(submitBtn, false, "تایید و ورود به پنل دانش‌آموز");
            }
        }
    });
});
