(function () {
  "use strict";

  const appToken = document.querySelector('meta[name="app-token"]').content;
  const MAX_PORTIONS = 5;
  const DAY_NAMES = {
    1: "周日",
    2: "周一",
    3: "周二",
    4: "周三",
    5: "周四",
    6: "周五",
    7: "周六",
  };
  const SCOPE_DAYS = {
    daily: [1, 2, 3, 4, 5, 6, 7],
    workdays: [2, 3, 4, 5, 6],
    weekends: [1, 7],
    sun: [1],
    mon: [2],
    tue: [3],
    wed: [4],
    thu: [5],
    fri: [6],
    sat: [7],
  };
  const SCOPE_LABELS = {
    daily: "每天",
    workdays: "工作日（周一到周五）",
    weekends: "周末（周日和周六）",
    sun: "周日",
    mon: "周一",
    tue: "周二",
    wed: "周三",
    thu: "周四",
    fri: "周五",
    sat: "周六",
  };

  const state = {
    overview: null,
    devices: [],
    deviceId: null,
    factor: 10,
    scope: "daily",
    rows: [],
    scopeDiffering: false,
    pendingDraft: null,
    confirmAction: null,
    inApp: false,
    toastTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function setHidden(element, hidden) {
    if (element) element.hidden = Boolean(hidden);
  }

  function setAlert(id, message, tone) {
    const element = $(id);
    if (!element) return;
    element.textContent = message || "";
    element.hidden = !message;
    if (message && tone) {
      element.className = "alert " + tone;
    }
  }

  function setGlobalAlert(message, tone) {
    setAlert("global-alert", message, tone || "error");
  }

  function setLoginAlert(message) {
    setAlert("login-alert", message, "error");
  }

  function setEditorError(message) {
    setAlert("editor-error", message, "error");
  }

  function showToast(message, tone) {
    const toast = $("toast");
    const firstLine = String(message || "").split("\n")[0];
    if (!firstLine) return;
    window.clearTimeout(state.toastTimer);
    toast.textContent = firstLine;
    toast.className = "toast" + (tone === "error" ? " error" : "");
    toast.hidden = false;
    state.toastTimer = window.setTimeout(
      () => {
        toast.hidden = true;
      },
      tone === "error" ? 6200 : 4200
    );
  }

  function friendlyMessage(data, fallback) {
    if (data && typeof data.message === "string" && data.message.trim()) {
      return data.message.trim();
    }
    return fallback || "操作失败，请稍后再试。";
  }

  async function api(path, options) {
    const opts = options || {};
    const init = {
      method: opts.method || "GET",
      headers: { "X-App-Token": appToken },
      cache: "no-store",
    };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      return {
        ok: false,
        error: "local_network_error",
        message: "无法连接本地面板。请确认启动时打开的窗口还开着，然后刷新页面。",
      };
    }
    let data;
    try {
      data = await response.json();
    } catch (error) {
      return {
        ok: false,
        error: "invalid_response",
        message: "本地面板返回了无法识别的内容，请刷新页面重试。",
      };
    }
    if (!data || typeof data !== "object") {
      return {
        ok: false,
        error: "invalid_response",
        message: "本地面板返回了无法识别的内容，请刷新页面重试。",
      };
    }
    return data;
  }

  function formatPortions(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value);
    return Number.isInteger(number) ? String(number) : String(Number(number.toFixed(2)));
  }

  function todayWeekday() {
    // JavaScript: 0=Sunday ... 6=Saturday. The cloud uses 1=Sunday ... 7=Saturday.
    return new Date().getDay() + 1;
  }

  function renderSession(session) {
    const local = session && session.expiresAtLocal ? session.expiresAtLocal : "";
    const label = local ? "已登录 · 有效期至 " + local : "已登录";
    $("session-label").textContent = label;
    $("session-label").title = label;
  }

  function showLoginView(message) {
    state.inApp = false;
    const dialog = $("confirm-dialog");
    if (dialog && dialog.open) dialog.close();
    state.confirmAction = null;
    setHidden($("app-view"), true);
    setHidden($("login-view"), false);
    setHidden($("session-box"), true);
    setLoginAlert(message || "");
    window.setTimeout(function () {
      const username = $("username-input");
      const password = $("password-input");
      if (username.value.trim()) {
        password.focus();
      } else {
        username.focus();
      }
    }, 60);
  }

  function showAppView() {
    state.inApp = true;
    setHidden($("login-view"), true);
    setHidden($("app-view"), false);
    setHidden($("session-box"), false);
  }

  function renderDeviceSelect() {
    const select = $("device-select");
    select.innerHTML = "";
    const devices = state.devices || [];
    if (!devices.length) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "没有找到 D4 喂食机";
      select.appendChild(option);
      select.disabled = true;
      return;
    }
    select.disabled = false;
    const hasSelected = devices.some((device) => device.id === state.deviceId);
    if (!hasSelected) {
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "请选择喂食机";
      placeholder.selected = true;
      select.appendChild(placeholder);
    }
    devices.forEach(function (device) {
      const option = document.createElement("option");
      option.value = String(device.id);
      option.textContent = device.name;
      if (device.id === state.deviceId) option.selected = true;
      select.appendChild(option);
    });
  }

  function renderDeviceMeta(plan) {
    if (!plan) {
      $("device-meta").textContent = "";
      return;
    }
    const factor = plan.device.factor || state.factor;
    $("device-meta").textContent = "D4 喂食机 · 每份 " + factor + " 克";
  }

  function renderEmptyPlan() {
    $("plan-summary").textContent = "请先选择或添加一台 D4 喂食机。";
    $("plan-summary").hidden = false;
    $("days-grid").innerHTML = "";
    setAlert("paused-alert", "", "warning");
    const badge = $("plan-badge");
    badge.textContent = "未连接设备";
    badge.className = "badge badge-muted";
  }

  function renderPlan(plan) {
    const badge = $("plan-badge");
    const days = Array.isArray(plan.days) ? plan.days : [];
    const totalMeals = days.reduce(
      (total, day) => total + (Array.isArray(day.meals) ? day.meals.length : 0),
      0
    );
    const pausedDays = Array.isArray(plan.pausedDays) ? plan.pausedDays : [];
    const grid = $("days-grid");
    grid.innerHTML = "";
    const today = todayWeekday();

    if (totalMeals === 0) {
      $("plan-summary").textContent =
        "还没有定时餐次。在下面添加一餐，到点就会自动出粮；也可以随时用右侧按钮立即出粮。";
      badge.textContent = "还没有计划";
      badge.className = "badge badge-muted";
    } else {
      $("plan-summary").textContent = plan.summary || "";
      if (pausedDays.length) {
        badge.textContent = "含暂停日期";
        badge.className = "badge badge-warn";
      } else {
        badge.textContent = "共 " + totalMeals + " 餐 · 已保存";
        badge.className = "badge badge-ok";
      }
    }

    if (pausedDays.length) {
      setAlert(
        "paused-alert",
        plan.pausedNote ||
          "部分日期处于暂停状态，保存修改不会自动恢复。请先在 P*KIT App 中恢复计划。",
        "warning"
      );
    } else {
      setAlert("paused-alert", "", "warning");
    }

    days.forEach(function (day) {
      const card = document.createElement("div");
      card.className = "day-card" + (day.weekday === today ? " is-today" : "");

      const head = document.createElement("div");
      head.className = "day-head";
      const name = document.createElement("span");
      name.className = "day-name";
      name.textContent = day.label;
      head.appendChild(name);
      if (day.weekday === today) {
        const tag = document.createElement("span");
        tag.className = "today-tag";
        tag.textContent = "今天";
        head.appendChild(tag);
      }
      card.appendChild(head);

      const mealsWrap = document.createElement("div");
      mealsWrap.className = "day-meals";
      const meals = Array.isArray(day.meals) ? day.meals : [];
      if (!meals.length) {
        const empty = document.createElement("div");
        empty.className = "day-empty";
        empty.textContent = "未安排";
        mealsWrap.appendChild(empty);
      } else {
        meals.forEach(function (meal) {
          const pill = document.createElement("div");
          pill.className = "meal-pill";
          const time = document.createElement("span");
          time.className = "meal-time";
          time.textContent = meal.time;
          const meta = document.createElement("span");
          meta.className = "meal-meta";
          meta.textContent =
            formatPortions(meal.portions) + " 份 · " + meal.grams + "g";
          pill.appendChild(time);
          pill.appendChild(meta);
          mealsWrap.appendChild(pill);
        });
      }
      card.appendChild(mealsWrap);

      if (day.suspended) {
        const paused = document.createElement("span");
        paused.className = "day-paused";
        paused.textContent = "已暂停";
        card.appendChild(paused);
      }
      grid.appendChild(card);
    });
  }

  function fillPortionSelect(select, selectedValue) {
    select.innerHTML = "";
    for (let count = 1; count <= MAX_PORTIONS; count += 1) {
      const option = document.createElement("option");
      option.value = String(count);
      option.textContent =
        count + " 份（" + count * state.factor + "g）";
      if (count === Number(selectedValue)) option.selected = true;
      select.appendChild(option);
    }
    if (!select.value) select.value = "1";
  }

  function renderNowControls() {
    const select = $("now-portions");
    const previous = select.value;
    fillPortionSelect(select, previous || "1");
    if (previous && select.querySelector('option[value="' + previous + '"]')) {
      select.value = previous;
    }
    $("now-feed-btn").disabled = !state.deviceId;
    setHidden($("now-result"), true);
  }

  function currentPlan() {
    return state.overview && state.overview.plan ? state.overview.plan : null;
  }

  function updateEditorHint() {
    const plan = currentPlan();
    let text;
    if (state.scopeDiffering) {
      text =
        "这些日期目前的计划不一致，这里先留空。添加你希望统一使用的餐次；保存后会替换所选日期的全部餐次，其他日期不变。";
    } else {
      text = "保存后会替换所选日期的全部餐次，其他日期不变。";
    }
    if (plan && Array.isArray(plan.pausedDays) && plan.pausedDays.length) {
      text += " 已暂停的日期不会自动恢复。";
    }
    $("editor-hint").textContent = text;
  }

  function mealEmptyMessage() {
    if (state.scopeDiffering) {
      return "这些日期目前的安排不一样。点“添加一餐”来设置你希望统一使用的时间。";
    }
    return "还没有餐次。点“添加一餐”安排出粮；直接保存会清空所选日期。";
  }

  function renderMealRows(focusLast) {
    const container = $("meal-rows");
    container.innerHTML = "";
    updateEditorHint();
    if (!state.rows.length) {
      const empty = document.createElement("div");
      empty.className = "meal-empty";
      empty.textContent = mealEmptyMessage();
      container.appendChild(empty);
      return;
    }
    state.rows.forEach(function (row, index) {
      const rowElement = document.createElement("div");
      rowElement.className = "meal-row";

      const timeInput = document.createElement("input");
      timeInput.type = "time";
      timeInput.step = "60";
      timeInput.value = row.time || "";
      timeInput.required = true;
      timeInput.setAttribute("aria-label", "第 " + (index + 1) + " 餐出粮时间");
      timeInput.addEventListener("input", function () {
        state.rows[index].time = timeInput.value;
      });

      const portionSelect = document.createElement("select");
      portionSelect.setAttribute("aria-label", "第 " + (index + 1) + " 餐出粮份数");
      fillPortionSelect(portionSelect, row.portions || 1);
      portionSelect.addEventListener("change", function () {
        state.rows[index].portions = Number(portionSelect.value);
      });

      const removeButton = document.createElement("button");
      removeButton.type = "button";
      removeButton.className = "icon-btn";
      removeButton.setAttribute("aria-label", "删除第 " + (index + 1) + " 餐");
      removeButton.innerHTML =
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 7h14M9 7V5.2c0-.7.5-1.2 1.2-1.2h3.6c.7 0 1.2.5 1.2 1.2V7m2.2 0-.7 11.2c0 1-.8 1.8-1.8 1.8H9.3c-1 0-1.8-.8-1.8-1.8L6.8 7M10 11v5M14 11v5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>';
      removeButton.addEventListener("click", function () {
        state.rows.splice(index, 1);
        renderMealRows();
      });

      rowElement.appendChild(timeInput);
      rowElement.appendChild(portionSelect);
      rowElement.appendChild(removeButton);
      container.appendChild(rowElement);
    });
    if (focusLast) {
      const inputs = container.querySelectorAll('input[type="time"]');
      const last = inputs[inputs.length - 1];
      if (last && !last.value) {
        last.focus();
      }
    }
  }

  function loadRowsForScope(scope) {
    const plan = currentPlan();
    if (!plan) return;
    state.scope = scope;
    $("scope-select").value = scope;
    setEditorError("");
    const weekdays = SCOPE_DAYS[scope] || SCOPE_DAYS.daily;
    const selectedDays = weekdays
      .map((weekday) => plan.days.find((day) => day.weekday === weekday))
      .filter(Boolean);
    const signature = (day) =>
      JSON.stringify((day.meals || []).map((meal) => [meal.seconds, meal.grams]));
    const first = selectedDays[0];
    const same =
      first &&
      selectedDays.length === weekdays.length &&
      selectedDays.every((day) => signature(day) === signature(first));
    state.scopeDiffering = !same;
    if (same) {
      state.rows = (first.meals || []).map(function (meal) {
        const portions = Number(meal.portions);
        return {
          time: meal.time,
          portions: Number.isFinite(portions)
            ? Math.min(MAX_PORTIONS, Math.max(1, Math.round(portions)))
            : 1,
        };
      });
    } else {
      state.rows = [];
    }
    renderMealRows();
  }

  function nextMealTime() {
    const used = new Set(state.rows.map((row) => row.time).filter(Boolean));
    let minutes = 8 * 60;
    if (state.rows.length) {
      const lastTime = state.rows[state.rows.length - 1].time;
      const match = /^(\d{2}):(\d{2})$/.exec(lastTime || "");
      if (match) {
        minutes = Math.min(
          23 * 60 + 30,
          Number(match[1]) * 60 + Number(match[2]) + 120
        );
      }
    }
    for (let step = 0; step < 48; step += 1) {
      const candidateMinutes = (minutes + step * 30) % (24 * 60);
      const text =
        String(Math.floor(candidateMinutes / 60)).padStart(2, "0") +
        ":" +
        String(candidateMinutes % 60).padStart(2, "0");
      if (!used.has(text)) return text;
    }
    return "08:00";
  }

  function addMeal() {
    setEditorError("");
    if (state.scopeDiffering && state.rows.length === 0) {
      state.scopeDiffering = false;
    }
    state.rows.push({ time: nextMealTime(), portions: 1 });
    renderMealRows(true);
  }

  function collectRows() {
    const result = [];
    const seen = new Set();
    for (let index = 0; index < state.rows.length; index += 1) {
      const row = state.rows[index];
      const time = String(row.time || "");
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) {
        throw new Error("请先填好第 " + (index + 1) + " 餐的出粮时间。");
      }
      const portions = Number(row.portions);
      if (!Number.isInteger(portions) || portions < 1 || portions > MAX_PORTIONS) {
        throw new Error(
          "第 " + (index + 1) + " 餐的份数应在 1–" + MAX_PORTIONS + " 之间。"
        );
      }
      if (seen.has(time)) {
        throw new Error("同一天里不能有两个 " + time + " 的餐次，请改掉一个。");
      }
      seen.add(time);
      result.push({ time: time, portions: portions });
    }
    result.sort((a, b) => a.time.localeCompare(b.time));
    return result;
  }

  function setLoginBusy(busy) {
    const button = $("login-btn");
    button.disabled = busy;
    button.classList.toggle("is-loading", busy);
    button.querySelector(".btn-label").textContent = busy
      ? "正在登录…"
      : "登录并连接喂食机";
  }

  function setSavingBusy(busy) {
    const saveButton = $("save-plan-btn");
    saveButton.disabled = busy;
    saveButton.classList.toggle("is-loading", busy);
    saveButton.textContent = busy ? "正在保存…" : "保存定时计划";
    $("clear-days-btn").disabled = busy;
    $("add-meal-btn").disabled = busy;
    $("scope-select").disabled = busy;
    const editor = document.querySelector(".editor-card");
    if (editor) editor.classList.toggle("is-saving", busy);
  }

  function setFeedBusy(busy) {
    const button = $("now-feed-btn");
    button.disabled = busy;
    button.classList.toggle("is-loading", busy);
    button.textContent = busy ? "正在出粮…" : "现在出粮";
  }

  function openConfirm(options) {
    const dialog = $("confirm-dialog");
    $("confirm-icon").textContent = options.icon || "🍽️";
    $("confirm-kicker").textContent = options.kicker || "请确认";
    $("confirm-title").textContent = options.title || "";
    $("confirm-message").textContent = options.message || "";
    const ok = $("confirm-ok");
    ok.textContent = options.confirmLabel || "确认";
    ok.className = "btn " + (options.tone === "danger" ? "danger-solid" : "accent");
    state.confirmAction = options.onConfirm || null;
    if (dialog.open) dialog.close();
    dialog.showModal();
  }

  function enterApp(data) {
    state.overview = data;
    state.devices = Array.isArray(data.devices) ? data.devices : [];
    state.overview.plan = data.plan || null;
    const plan = data.plan || null;
    if (plan) {
      state.deviceId = plan.device.id;
      state.factor = plan.device.factor || 10;
    } else {
      state.deviceId =
        state.devices.length === 1 ? state.devices[0].id : null;
    }

    showAppView();
    renderSession(data.session);
    renderDeviceSelect();
    const topGrid = document.querySelector(".top-grid");
    const editorCard = document.querySelector(".editor-card");
    const quickHelp = document.querySelector(".quick-help");
    setGlobalAlert("");

    if (!plan) {
      renderEmptyPlan();
      setHidden(topGrid, true);
      setHidden(editorCard, true);
      setHidden(quickHelp, true);
      if (data.devices && data.devices.length > 0) {
        setGlobalAlert(
          data.message || "找到多台 D4 喂食机，请先在上方选择要管理的那一台。",
          "warning"
        );
      } else {
        setGlobalAlert(
          data.message || "这个账号下没有找到 D4 喂食机，请先在 P*KIT App 里添加设备。",
          "error"
        );
      }
      return;
    }

    setHidden(topGrid, false);
    setHidden(editorCard, false);
    setHidden(quickHelp, false);
    renderDeviceMeta(plan);
    renderPlan(plan);
    renderNowControls();

    if (state.pendingDraft) {
      const draft = state.pendingDraft;
      state.pendingDraft = null;
      state.scope = draft.scope;
      $("scope-select").value = draft.scope;
      state.scopeDiffering = false;
      state.rows = draft.rows.map((row) => ({
        time: row.time,
        portions: row.portions,
      }));
      renderMealRows();
      $("editor-hint").textContent =
        "已恢复你刚才填写的内容。确认无误后，请再次点击保存或清空。";
    } else {
      loadRowsForScope(state.scope);
    }
  }

  async function loadOverview(options) {
    const opts = options || {};
    const deviceId = opts.deviceId;
    const query =
      deviceId !== undefined && deviceId !== null
        ? "?device_id=" + encodeURIComponent(deviceId)
        : "";
    const data = await api("/api/overview" + query);
    if (data.authRequired || data.error === "auth_required") {
      showLoginView(opts.initial ? "" : friendlyMessage(data, "登录已过期，请重新登录。"));
      return false;
    }
    if (!data.ok) {
      if (opts.initial || !state.inApp) {
        showLoginView(friendlyMessage(data, "读取数据失败，请稍后再试。"));
      } else {
        setGlobalAlert(friendlyMessage(data), "error");
        showToast(friendlyMessage(data), "error");
      }
      return false;
    }
    enterApp(data);
    if (opts.toastOnSuccess) showToast("已刷新最新数据");
    return true;
  }

  async function handleLoginSubmit(event) {
    event.preventDefault();
    setLoginAlert("");
    const username = $("username-input").value.trim();
    const password = $("password-input").value;
    if (!username) {
      setLoginAlert("请先输入 P*KIT 账号（手机号或邮箱）。");
      $("username-input").focus();
      return;
    }
    if (!password) {
      setLoginAlert("请输入 P*KIT 账号密码。");
      $("password-input").focus();
      return;
    }
    setLoginBusy(true);
    const data = await api("/api/login", {
      method: "POST",
      body: { username: username, password: password },
    });
    $("password-input").value = "";
    setLoginBusy(false);
    if (data.authRequired || data.error === "auth_required") {
      setLoginAlert(friendlyMessage(data, "登录已过期，请重新登录。"));
      return;
    }
    if (!data.ok) {
      setLoginAlert(friendlyMessage(data, "登录失败，请检查账号和密码后重试。"));
      $("password-input").focus();
      return;
    }
    showToast("登录成功");
    const loaded = await loadOverview({ initial: true });
    if (!loaded) {
      setLoginAlert("登录成功，但读取设备失败，请稍后刷新重试。");
    }
  }

  async function handleRefresh() {
    const button = $("refresh-btn");
    if (button.disabled) return;
    button.disabled = true;
    await loadOverview({
      deviceId: state.deviceId,
      toastOnSuccess: true,
    });
    button.disabled = false;
  }

  async function handleLogout() {
    const button = $("logout-btn");
    if (button.disabled) return;
    button.disabled = true;
    const data = await api("/api/logout", { method: "POST", body: {} });
    button.disabled = false;
    if (!data.ok) {
      showToast(friendlyMessage(data, "退出失败，请重试。"), "error");
      return;
    }
    state.overview = null;
    state.devices = [];
    state.deviceId = null;
    state.pendingDraft = null;
    state.rows = [];
    state.scope = "daily";
    $("username-input").value = "";
    $("password-input").value = "";
    showLoginView("");
    showToast("已退出本机登录，密码没有被保存");
  }

  async function handleDeviceChange() {
    const select = $("device-select");
    if (!select.value) return;
    select.disabled = true;
    state.pendingDraft = null;
    state.scope = "daily";
    state.rows = [];
    state.scopeDiffering = false;
    state.deviceId = Number(select.value);
    await loadOverview({ deviceId: state.deviceId });
    if ($("device-select")) $("device-select").disabled = false;
  }

  function showFeedConfirm() {
    const plan = currentPlan();
    if (!plan || !state.deviceId) return;
    const portions = Number($("now-portions").value) || 1;
    const grams = portions * (plan.device.factor || state.factor);
    openConfirm({
      icon: "🍽️",
      kicker: "立即出粮",
      title: "现在出 " + portions + " 份粮？",
      message:
        "「" +
        plan.device.name +
        "」会立即出粮 " +
        portions +
        " 份（" +
        grams +
        "g），不会修改定时计划。确认后无法撤回。",
      confirmLabel: "确认出粮",
      tone: "accent",
      onConfirm: function () {
        performFeedNow(portions);
      },
    });
  }

  async function performFeedNow(portions) {
    setFeedBusy(true);
    setHidden($("now-result"), true);
    const data = await api("/api/feed-now", {
      method: "POST",
      body: {
        device_id: state.deviceId,
        portions: portions,
        confirm: true,
      },
    });
    if (data.authRequired || data.error === "auth_required") {
      setFeedBusy(false);
      showLoginView(friendlyMessage(data, "登录已过期，请重新输入账号密码。"));
      return;
    }
    const resultElement = $("now-result");
    if (!data.ok) {
      const message = friendlyMessage(data, "立即出粮失败，请稍后重试。");
      resultElement.textContent = message;
      resultElement.className = "inline-result error";
      setHidden(resultElement, false);
      setFeedBusy(false);
      showToast(message, "error");
      return;
    }
    const message = friendlyMessage(data, "已提交立即出粮。");
    resultElement.textContent = message;
    resultElement.className = "inline-result ok";
    setHidden(resultElement, false);
    setFeedBusy(false);
    showToast(message);
  }

  function setSavedPlan(plan, message, session) {
    if (!state.overview) state.overview = {};
    state.overview.plan = plan;
    if (session) state.overview.session = session;
    state.factor = plan.device.factor || state.factor;
    state.deviceId = plan.device.id;
    renderSession(state.overview.session);
    renderDeviceMeta(plan);
    renderPlan(plan);
    renderNowControls();
    loadRowsForScope(state.scope);
    showToast(message);
  }

  async function submitPlan(scope, rows) {
    if (!state.deviceId) {
      setEditorError("请先选择一台喂食机。");
      return;
    }
    setEditorError("");
    const draft = {
      scope: scope,
      rows: rows.map((row) => ({ time: row.time, portions: row.portions })),
    };
    state.pendingDraft = draft;
    setSavingBusy(true);
    const data = await api("/api/plan/save", {
      method: "POST",
      body: {
        device_id: state.deviceId,
        days: scope,
        meals: rows,
      },
    });
    if (data.authRequired || data.error === "auth_required") {
      setSavingBusy(false);
      showLoginView(friendlyMessage(data, "登录已过期，请重新输入账号密码。"));
      return;
    }
    if (!data.ok) {
      state.pendingDraft = null;
      setSavingBusy(false);
      setEditorError(friendlyMessage(data, "保存失败，请稍后重试。"));
      showToast(friendlyMessage(data, "保存失败，请稍后重试。"), "error");
      return;
    }
    state.pendingDraft = null;
    setSavingBusy(false);
    if (data.plan) {
      setSavedPlan(data.plan, friendlyMessage(data, "定时计划已保存。"), data.session);
    }
  }

  function confirmClear(scope) {
    openConfirm({
      icon: "🧹",
      kicker: "清空定时计划",
      title: "清空所选日期的餐次？",
      message:
        "将删除「" +
        (SCOPE_LABELS[scope] || scope) +
        "」的全部定时餐次，其他日期不变。这个操作会写入云端。",
      confirmLabel: "确认清空",
      tone: "danger",
      onConfirm: function () {
        submitPlan(scope, []);
      },
    });
  }

  function handleSavePlan() {
    if ($("save-plan-btn").disabled) return;
    setEditorError("");
    let rows;
    try {
      rows = collectRows();
    } catch (error) {
      setEditorError(error.message || "请检查定时餐次。");
      return;
    }
    if (!rows.length) {
      confirmClear(state.scope);
      return;
    }
    submitPlan(state.scope, rows);
  }

  function handleClearClick() {
    if ($("clear-days-btn").disabled) return;
    setEditorError("");
    confirmClear(state.scope);
  }

  function handleScopeChange() {
    loadRowsForScope($("scope-select").value);
  }

  function bindEvents() {
    $("login-form").addEventListener("submit", handleLoginSubmit);
    $("refresh-btn").addEventListener("click", handleRefresh);
    $("logout-btn").addEventListener("click", handleLogout);
    $("device-select").addEventListener("change", handleDeviceChange);
    $("now-feed-btn").addEventListener("click", showFeedConfirm);
    $("scope-select").addEventListener("change", handleScopeChange);
    $("add-meal-btn").addEventListener("click", addMeal);
    $("save-plan-btn").addEventListener("click", handleSavePlan);
    $("clear-days-btn").addEventListener("click", handleClearClick);

    const dialog = $("confirm-dialog");
    $("confirm-cancel").addEventListener("click", function () {
      state.confirmAction = null;
      dialog.close();
    });
    $("confirm-ok").addEventListener("click", function () {
      const action = state.confirmAction;
      state.confirmAction = null;
      dialog.close();
      if (typeof action === "function") action();
    });
    dialog.addEventListener("close", function () {
      state.confirmAction = null;
    });
    dialog.addEventListener("click", function (event) {
      if (event.target === dialog) {
        state.confirmAction = null;
        dialog.close();
      }
    });
  }

  async function start() {
    bindEvents();
    loadRowsForScope("daily");
    await loadOverview({ initial: true });
  }

  start();
})();
