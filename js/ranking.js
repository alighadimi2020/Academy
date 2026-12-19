(() => {
  "use strict";

  let students = [];
  let currentUser = null;
  let totalStudents = 0;
  let requestNumber = 0;
  let unit = "ساعت";
  let lastUpdatedAt = null;

  const $ = (selector) => document.querySelector(selector);

  const faNumber = new Intl.NumberFormat("fa-IR");
  const faDate = new Intl.DateTimeFormat("fa-IR", {
    dateStyle: "medium",
    timeStyle: "short",
  });

  const toFa = (value) => faNumber.format(value);

  const clearChildren = (node) => {
    while (node.firstChild) node.removeChild(node.firstChild);
  };

  const state = {
    query: "",
    page: 1,
    pageSize: Number($("#pageSize").value),
  };

  function getRankedStudents() {
    return [...students]
      .sort((a, b) => b.score - a.score)
      .map((student, index) => ({ ...student, rank: index + 1 }));
  }

  function getVisibleStudents() {
    const query = state.query.toLocaleLowerCase("fa");

    return getRankedStudents().filter((student) =>
      student.name.toLocaleLowerCase("fa").includes(query)
    );

  }

  function renderOverview() {
    const ranked = getRankedStudents();
    const current = currentUser?.rank ? currentUser : ranked.find((student) => student.isCurrent);

    $("#myRank").textContent = current ? toFa(current.rank) : "—";
    $("#myScore").textContent = current ? `${toFa(current.score)} ${unit}` : "—";
    $("#studentTotal").textContent = toFa(totalStudents);
    $("#lastUpdated").textContent = lastUpdatedAt ? faDate.format(lastUpdatedAt) : "—";

    renderPodium(ranked.slice(0, 3));
  }

  function renderPodium(topThree) {
    const container = $("#podiumList");
    clearChildren(container);

    topThree.forEach((student, index) => {
      const item = document.createElement("article");
      item.className = `podium-item rank-${index + 1}`;

      const top = document.createElement("div");
      top.className = "podium-top";

      const medal = document.createElement("span");
      medal.className = "rank-medal";
      medal.textContent = toFa(index + 1);

      const avatar = document.createElement("span");
      avatar.className = "podium-avatar";
      avatar.textContent = student.avatar || "—";

      top.append(medal, avatar);

      const name = document.createElement("strong");
      name.className = "podium-name";
      name.textContent = student.name;

      const score = document.createElement("span");
      score.className = "podium-score";
      score.textContent = `${toFa(student.score)} ${unit}`;

      item.append(top, name, score);
      container.append(item);
    });
  }

  function createRankCell(student) {
    const cell = document.createElement("td");
    cell.className = "rank-cell";

    const chip = document.createElement("span");
    chip.className = "rank-chip";

    if (student.rank === 1) chip.classList.add("gold");
    else if (student.rank === 2) chip.classList.add("silver");
    else if (student.rank === 3) chip.classList.add("bronze");

    chip.textContent = toFa(student.rank);
    cell.append(chip);

    return cell;
  }

  function createNameCell(student) {
    const cell = document.createElement("td");
    const wrap = document.createElement("div");
    wrap.className = "student-cell";

    const avatar = document.createElement("span");
    avatar.className = "student-avatar";
    avatar.textContent = student.avatar || "—";

    const name = document.createElement("span");
    name.textContent = student.name;

    wrap.append(avatar, name);

    if (student.isCurrent) {
      const tag = document.createElement("span");
      tag.className = "you-tag";
      tag.textContent = "شما";
      wrap.append(tag);
    }

    cell.append(wrap);
    return cell;
  }

  function createStatusCell(student) {
    const cell = document.createElement("td");
    const pill = document.createElement("span");

    let label = "در فهرست";
    let modifier = "";

    if (student.isCurrent) {
      label = "رتبه شما";
      modifier = " current";
    } else if (student.rank <= 3) {
      label = "سه رتبه برتر";
      modifier = " top";
    }

    pill.className = `status-pill${modifier}`;
    pill.textContent = label;

    cell.append(pill);
    return cell;
  }

  function renderTable() {
    const list = getVisibleStudents();
    const pageCount = Math.max(1, Math.ceil(list.length / state.pageSize));

    if (state.page > pageCount) state.page = pageCount;

    const start = (state.page - 1) * state.pageSize;
    const visible = list.slice(start, start + state.pageSize);

    const body = $("#rankingTableBody");
    clearChildren(body);

    visible.forEach((student) => {
      const row = document.createElement("tr");
      if (student.isCurrent) row.classList.add("current-student");

      const scoreCell = document.createElement("td");
      scoreCell.className = "score-cell";
      scoreCell.textContent = `${toFa(student.score)} ${unit}`;

      const hoursCell = document.createElement("td");
      hoursCell.textContent = toFa(student.total_hours ?? 0);

      row.append(
        createRankCell(student),
        createNameCell(student),
        scoreCell,
        hoursCell,
        createStatusCell(student)
      );

      body.append(row);
    });

    const isEmpty = list.length === 0;
    $("#emptyState").hidden = !isEmpty;
    $(".table-wrap table").style.display = isEmpty ? "none" : "";

    $("#rowsInfo").textContent = isEmpty
      ? "نتیجه‌ای برای نمایش وجود ندارد"
      : `نمایش ${toFa(start + 1)} تا ${toFa(
          Math.min(start + state.pageSize, list.length)
        )} از ${toFa(list.length)} دانش‌آموز`;

    renderPagination(pageCount);
  }

  function renderPagination(pageCount) {
    const container = $("#pageNumbers");
    clearChildren(container);

    const maxButtons = 5;
    let first = Math.max(1, state.page - 2);
    let last = Math.min(pageCount, first + maxButtons - 1);
    first = Math.max(1, last - maxButtons + 1);

    for (let page = first; page <= last; page++) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "page-number" + (page === state.page ? " active" : "");
      button.textContent = toFa(page);
      button.setAttribute("aria-label", `صفحه ${page}`);

      if (page === state.page) {
        button.setAttribute("aria-current", "page");
      }

      button.addEventListener("click", () => {
        state.page = page;
        renderTable();
      });

      container.append(button);
    }

    $("#prevPage").disabled = state.page <= 1;
    $("#nextPage").disabled = state.page >= pageCount;
  }

  function setData({ students: newStudents = [], currentUser: newUser = null, total = newStudents.length, lastUpdatedAt: newDate = null }) {
    students = Array.isArray(newStudents) ? newStudents : [];
    totalStudents = total;
    currentUser = newUser;
    lastUpdatedAt = newDate;

    state.page = 1;

    renderOverview();
    renderTable();
  }

  function reset() {
    setData({ students: [], currentUser: null, lastUpdatedAt: null });
  }

  window.PayehRanking = { setData, reset };

  $("#searchInput").addEventListener("input", (event) => {
    state.query = event.target.value.trim();
    state.page = 1;
    renderTable();
  });

  async function loadRanking() {
    const id = ++requestNumber;
    const metric = $("#sortSelect").value;
    const status = $("#rankingStatus");
    status.textContent = "در حال دریافت رتبه‌بندی…";
    try {
      const response = await fetch(`/api/consultations/ranking/?metric=${metric}&_t=${Date.now()}`, {
        credentials: "same-origin", cache: "no-store",
      });
      if (id !== requestNumber) return;
      if (response.status === 401) {
        location.assign("login.html");
        return;
      }
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (id !== requestNumber) return;
      unit = { hours: "ساعت", tests: "تست", avg_tests: "تست/روز" }[metric];
      setData({
        students: data.leaderboard.map(row => ({ ...row, isCurrent: row.is_me, avatar: row.name[0] })),
        total: data.total_students, currentUser: data.my_stats, lastUpdatedAt: new Date(),
      });
      status.textContent = data.total_students > students.length ? "نمایش ۵۰ نفر برتر" : "";
    } catch {
      if (id !== requestNumber) return;
      reset();
      status.textContent = "دریافت رتبه‌بندی ممکن نشد. دوباره تلاش کنید.";
    }
  }

  $("#sortSelect").addEventListener("change", loadRanking);

  $("#pageSize").addEventListener("change", (event) => {
    state.pageSize = Number(event.target.value) || 8;
    state.page = 1;
    renderTable();
  });

  $("#prevPage").addEventListener("click", () => {
    if (state.page > 1) {
      state.page--;
      renderTable();
    }
  });

  $("#nextPage").addEventListener("click", () => {
    const pageCount = Math.max(
      1,
      Math.ceil(getVisibleStudents().length / state.pageSize)
    );

    if (state.page < pageCount) {
      state.page++;
      renderTable();
    }
  });

  loadRanking();
})();