// Only measured activity counts towards the numerical goals.
const StudyProgress = (() => {
    const fa = new Intl.NumberFormat("fa-IR");
    function duration(seconds) {
        const hours = Math.floor(seconds / 3600);
        const minutes = Math.floor(seconds / 60) % 60;
        const rest = seconds % 60;
        return [
            hours && `${fa.format(hours)} ساعت`,
            minutes && `${fa.format(minutes)} دقیقه`,
            rest && `${fa.format(rest)} ثانیه`,
        ].filter(Boolean).join(" و ") || "۰ دقیقه";
    }

    function measure(actual, goal) {
        const remaining = Math.max(0, goal - actual);
        return {actual, goal, remaining};
    }

    function assess(report) {
        const time = measure(report.elapsed_seconds ?? (report.minutes || 0) * 60, (report.planned_minutes || 0) * 60);
        const tests = measure(Number(report.test_count || 0), report.planned_tests || 0);
        const state = time.remaining || tests.remaining ? "short" :
            time.goal || tests.goal ? "met" : "unplanned";
        const label = {short: "ناقص", met: "اهداف عددی محقق شد", unplanned: "بدون هدف عددی"}[state];
        return {time, tests, state, label};
    }
    return {duration, assess};
})();
