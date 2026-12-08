(function () {
    if (window.__payehPasswordToggleBound) return;
    window.__payehPasswordToggleBound = true;

    document.addEventListener("click", (event) => {
        const btn = event.target.closest("[data-password-toggle], .payeh-login__password-toggle, .pwd-toggle-btn, .mgr-pwd-toggle");
        if (!btn) return;

        event.preventDefault();
        const targetId = btn.getAttribute("data-target");
        let input = targetId ? document.getElementById(targetId) : null;
        if (!input) {
            const container = btn.closest(".payeh-login__input-wrapper, .payeh-pwd-wrap, div");
            input = container ? container.querySelector('input[type="password"], input[type="text"]') : null;
        }
        if (!input) return;

        const makeVisible = input.type === "password";
        input.type = makeVisible ? "text" : "password";

        btn.classList.toggle("is-visible", makeVisible);
        btn.setAttribute("aria-pressed", makeVisible ? "true" : "false");
        btn.setAttribute("aria-label", makeVisible ? "مخفی کردن رمز عبور" : "نمایش رمز عبور");

        const openIcon = btn.querySelector(".payeh-login__eye-open");
        const closedIcon = btn.querySelector(".payeh-login__eye-closed");
        if (openIcon || closedIcon) {
            if (openIcon) openIcon.style.display = makeVisible ? "none" : "block";
            if (closedIcon) closedIcon.style.display = makeVisible ? "block" : "none";
        } else {
            btn.style.color = makeVisible ? "#0B3DFF" : "#94a3b8";
        }
    });
})();
