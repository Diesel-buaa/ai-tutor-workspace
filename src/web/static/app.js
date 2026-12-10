/* 数理伴学私教 AI 工作台 — Codex × Antigravity 前端交互控制器 */
(function () {
  "use strict";

  const VIEW_LABELS = {
    review: "每日复盘",
    masterplan: "总纲与图谱",
    playbook: "共性教研库",
    settings: "环境与模型",
  };

  const state = {
    theme: localStorage.getItem("tutor_theme") || "light",
    activeTab: "review",
    copilotOpen: true,
    students: [],
    studentFilter: "active",
    currentSlug: null,
    currentDetail: null,
    currentReportDate: null,
    currentReportData: null,
    selectedVariantIds: new Set(),
    playbookCards: [],
    playbookStats: null,
    playbookSubject: "全部",
    windowPinned: false,
  };

  // ==================== 基础工具函数 ====================

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function normalizeLatexText(raw) {
    return String(raw ?? "")
      .replace(/\\n/g, "\n")
      .replace(/\\textbf\{([^{}]*)\}/g, "**$1**");
  }

  function renderMathInContainer(el) {
    if (!el || typeof window.renderMathInElement !== "function") return;
    try {
      window.renderMathInElement(el, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "\\[", right: "\\]", display: true },
          { left: "$", right: "$", display: false },
          { left: "\\(", right: "\\)", display: false },
        ],
        throwOnError: false,
      });
    } catch (e) {
      console.warn("KaTeX render warning:", e);
    }
  }

  function renderMarkdownWithMath(el, mdText) {
    if (!el) return;
    const cleaned = normalizeLatexText(mdText);
    if (window.marked && typeof window.marked.parse === "function") {
      el.innerHTML = window.marked.parse(cleaned, { breaks: true });
    } else {
      el.innerHTML = "<pre>" + escapeHtml(cleaned) + "</pre>";
    }
    renderMathInContainer(el);
  }

  function linkifyEvidenceRefs(text) {
    const safe = escapeHtml(text);
    return safe.replace(
      /\[?(?:分屏)?#(\d{1,2})(?:\s*[-~至,，]\s*(?:分屏)?#?(\d{1,2}))?\]?/g,
      (match, p1) => {
        const pad = String(p1).padStart(2, "0");
        const cleanLabel = match.replace(/^\[|\]$/g, "");
        return `<span class="ev-link" data-ev-page="分屏#${pad}" title="调阅原群截图 分屏#${pad}">${cleanLabel} ↗</span>`;
      }
    );
  }

  function showToast(msg, _type = "info", durationMs = 3200) {
    const box = $("toastContainer");
    const item = document.createElement("div");
    item.className = "toast-item";
    item.textContent = msg;
    box.appendChild(item);
    setTimeout(() => item.remove(), durationMs);
  }

  function setLoading(visible, title = "正在处理...", sub = "请稍候") {
    const overlay = $("loadingOverlay");
    if (visible) {
      $("loadingTitle").textContent = title;
      $("loadingSub").textContent = sub;
      overlay.classList.remove("hidden");
    } else {
      overlay.classList.add("hidden");
    }
  }

  function openModal(id) {
    $(id)?.classList.remove("hidden");
  }

  function closeModal(id) {
    $(id)?.classList.add("hidden");
  }

  async function apiFetch(url, options = {}) {
    const opts = { ...options };
    if (opts.json !== undefined) {
      opts.headers = {
        "Content-Type": "application/json",
        ...(opts.headers || {}),
      };
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const resp = await fetch(url, opts);
    const ctype = resp.headers.get("content-type") || "";
    const payload = ctype.includes("application/json")
      ? await resp.json()
      : { detail: await resp.text() };
    if (!resp.ok) {
      throw new Error(payload?.detail || `请求失败 (${resp.status})`);
    }
    return payload;
  }

  function defaultTeachingDateISO() {
    const now = new Date();
    if (now.getHours() < 1) {
      now.setDate(now.getDate() - 1);
    }
    return now.toISOString().slice(0, 10);
  }

  function applyTheme(theme) {
    state.theme = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", state.theme);
    localStorage.setItem("tutor_theme", state.theme);
    if (state.currentDetail) {
      renderMiniScoreSvg(state.currentDetail.profile, state.currentDetail.exam_milestones || []);
    }
  }

  function updateBreadcrumbs() {
    const stuName = state.currentDetail?.profile?.student_name || "工作台";
    $("topBreadcrumbStudent").textContent =
      state.activeTab === "playbook"
        ? "跨学生教研"
        : state.activeTab === "settings"
        ? "工作台"
        : stuName;
    $("topBreadcrumbView").textContent = VIEW_LABELS[state.activeTab] || "每日复盘";
    $("reviewTopMeta").classList.toggle("hidden", state.activeTab !== "review");
    $("btnToggleCopilot").classList.toggle("hidden", state.activeTab !== "review");
  }

  // ==================== 左侧栏：学生列表与迷你趋势线 ====================

  async function loadStudents(preferSlug = null) {
    const data = await apiFetch("/api/students");
    state.students = data.students || [];
    renderStudentList();

    const targetSlug =
      preferSlug ||
      state.currentSlug ||
      (state.students.find((s) => s.status === "active") || state.students[0])?.slug;

    if (targetSlug) {
      await selectStudent(targetSlug);
    }
  }

  function renderStudentList() {
    const container = $("studentList");
    container.innerHTML = "";
    const filtered = state.students.filter((s) =>
      state.studentFilter === "all" ? true : s.status === "active"
    );

    if (!filtered.length) {
      container.innerHTML = `<div class="subtle-note" style="padding:10px 12px;">暂无学生档案</div>`;
      return;
    }

    filtered.forEach((stu) => {
      const div = document.createElement("div");
      div.className = "stu-thread" + (stu.slug === state.currentSlug ? " active" : "");

      let dotClass = "";
      if (stu.status === "active") {
        const align = stu.latest_alignment_status || "";
        dotClass = align.includes("严重") ? "severe" : align.includes("轻度") ? "warn" : "ok";
      }

      const focusStr = (stu.focus_subjects || []).slice(0, 2).join("·");
      const metaParts = [stu.region_subjects || "高中", focusStr, stu.latest_report_date].filter(Boolean);
      const rightTag = stu.short_term_target_score ? `${stu.short_term_target_score}` : stu.current_plan_version || "v1.0";

      div.innerHTML = `
        <div class="stu-thread-line1">
          <div class="stu-thread-name">
            <span class="stu-dot ${dotClass}"></span>
            <span>${escapeHtml(stu.student_name)}</span>
          </div>
          <span class="stu-thread-score">${escapeHtml(rightTag)}</span>
        </div>
        <div class="stu-thread-meta">${escapeHtml(metaParts.join(" · "))}</div>
      `;
      div.addEventListener("click", () => selectStudent(stu.slug));
      container.appendChild(div);
    });
  }

  async function selectStudent(slug) {
    state.currentSlug = slug;
    renderStudentList();

    const detail = await apiFetch(`/api/students/${encodeURIComponent(slug)}`);
    state.currentDetail = detail;
    updateBreadcrumbs();

    renderStudentMiniHud(detail);
    renderMasterPlanTab(detail);
    renderSnapshotSelect(detail.snapshots || []);

    const reports = detail.reports || [];
    const sel = $("reportDateSelect");
    sel.innerHTML = "";
    if (!reports.length) {
      sel.innerHTML = `<option value="">无复盘记录</option>`;
      state.currentReportDate = null;
      state.currentReportData = null;
      renderEmptyReportState();
    } else {
      reports.forEach((r) => {
        const opt = document.createElement("option");
        opt.value = r.teaching_date;
        opt.textContent = r.teaching_date;
        sel.appendChild(opt);
      });
      state.currentReportDate = reports[0].teaching_date;
      sel.value = state.currentReportDate;
      await loadDailyReport(slug, state.currentReportDate);
    }
  }

  function renderStudentMiniHud(detail) {
    const p = detail.profile;
    $("hudStudentName").textContent = `${p.student_name} (${p.current_plan_version || "v1.0"})`;
    $("hudRegionSubj").textContent = `${p.region_subjects || "高中理科"} · 昵称 ${(p.wechat_aliases || []).join("/") || "同名"}`;
    const grp = p.chat_group_name || "未绑定伴学群";
    $("hudGroupBinding").textContent = grp;
    $("hudGroupBinding").title = grp;

    $("hudBaseScore").textContent = p.baseline_total_score ? `${p.baseline_total_score}` : "--";
    $("hudShortScore").textContent = p.short_term_target_score ? `${p.short_term_target_score}` : "--";
    $("hudLongScore").textContent = p.long_term_target_score ? `${p.long_term_target_score}` : "--";

    renderMiniScoreSvg(p, detail.exam_milestones || []);
  }

  function renderMiniScoreSvg(profile, exams) {
    const box = $("miniScoreChart");
    const points = [];
    if (profile.baseline_total_score) {
      points.push({ val: Number(profile.baseline_total_score) });
    }
    exams.forEach((e) => points.push({ val: Number(e.total_score) }));

    if (!points.length) {
      box.innerHTML = `<span class="subtle-note" style="font-size:11px;">暂无实考锚点</span>`;
      return;
    }

    const isDark = state.theme === "dark";
    const lineColor = isDark ? "#d4d4d8" : "#27272a";
    const guideColor = isDark ? "#52525b" : "#d4d4d8";
    const labelColor = isDark ? "#a1a1aa" : "#52525b";

    const w = 200;
    const h = 42;
    const target = Number(profile.short_term_target_score || points[0].val + 30);
    const allVals = [...points.map((p) => p.val), target];
    const minV = Math.min(...allVals) - 12;
    const maxV = Math.max(...allVals) + 12;
    const span = Math.max(18, maxV - minV);

    const toY = (v) => Math.round(h - 7 - ((v - minV) / span) * (h - 16));
    const toX = (i) =>
      points.length === 1 ? Math.round(w / 2) : Math.round(14 + (i / (points.length - 1)) * (w - 28));

    const targetY = toY(target);
    const polyPts = points.map((p, i) => `${toX(i)},${toY(p.val)}`).join(" ");
    const dots = points
      .map(
        (p, i) => `
        <circle cx="${toX(i)}" cy="${toY(p.val)}" r="2.2" fill="${lineColor}" />
        <text x="${toX(i)}" y="${Math.max(9, toY(p.val) - 4)}" text-anchor="middle" font-size="9" fill="${labelColor}">${p.val}</text>
      `
      )
      .join("");

    box.innerHTML = `
      <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
        <line x1="4" y1="${targetY}" x2="${w - 4}" y2="${targetY}" stroke="${guideColor}" stroke-dasharray="2,2" stroke-width="1" />
        ${points.length > 1 ? `<polyline fill="none" stroke="${lineColor}" stroke-width="1.35" points="${polyPts}" />` : ""}
        ${dots}
      </svg>
    `;
  }

  // ==================== 中央无框文档流 (Artifact Stream) ====================

  function renderEmptyReportState() {
    $("reportEmptyState").classList.remove("hidden");
    $("reportContentScroll").classList.add("hidden");
    $("btnViewScreenshots").classList.add("hidden");
    $("reportStatusBadge").textContent = "无报告";
    $("reportStatusBadge").className = "badge-quiet";
    $("reportAlignmentBadge").textContent = "";
    $("reportAlignmentBadge").className = "badge-quiet hidden";
    $("discussionThread").innerHTML = `<div class="copilot-empty">生成复盘文档后，可在此直接与 AI 商议微调。</div>`;
  }

  async function loadDailyReport(slug, teachingDate) {
    const payload = await apiFetch(
      `/api/students/${encodeURIComponent(slug)}/reports/${encodeURIComponent(teachingDate)}`
    );
    state.currentReportDate = teachingDate;
    state.currentReportData = payload;
    const vps = payload.report.variant_problems || [];
    state.selectedVariantIds = new Set(vps.map((v) => v.problem_id));
    renderReportWorkspace(payload);
  }

  function renderReportWorkspace(payload) {
    const rep = payload.report;
    const shots = payload.screenshots || [];

    $("reportEmptyState").classList.add("hidden");
    $("reportContentScroll").classList.remove("hidden");

    $("docMainTitle").textContent = `${rep.student_name} · 每日学情复盘与推进规划`;
    $("docWindowTag").textContent = `${rep.teaching_date} · ${rep.time_window_label || "01:00–次日01:00"}`;
    $("alignmentModelTag").textContent = rep.model_used || "";

    const statusEl = $("reportStatusBadge");
    statusEl.textContent = rep.status === "confirmed" ? "已归档" : "草案";
    statusEl.className = `badge-quiet ${rep.status === "confirmed" ? "ok" : ""}`;

    const ga = rep.goal_alignment || {};
    const alignStr = ga.alignment_status || "正常推进";
    const alignBadge = $("reportAlignmentBadge");
    alignBadge.textContent = alignStr;
    const alignCls = alignStr.includes("严重")
      ? "severe"
      : alignStr.includes("轻度")
      ? "warn"
      : "ok";
    alignBadge.className = `badge-quiet ${alignCls}`;

    if (shots.length) {
      $("screenshotCount").textContent = String(shots.length);
      $("btnViewScreenshots").classList.remove("hidden");
    } else {
      $("btnViewScreenshots").classList.add("hidden");
    }

    // 偏航预警 Callout
    const driftBox = $("driftWarningBox");
    if (ga.drift_warning) {
      driftBox.innerHTML = `<strong>偏航预警：</strong>${linkifyEvidenceRefs(ga.drift_warning)}`;
      driftBox.classList.remove("hidden");
    } else {
      driftBox.classList.add("hidden");
    }

    // 共性教研库可折叠参考条
    const tips = rep.matched_playbook_tips || [];
    const pbBlock = $("playbookMatchBlock");
    const pbList = $("playbookMatchList");
    pbList.innerHTML = "";
    if (tips.length) {
      pbBlock.classList.remove("hidden");
      tips.forEach((tip) => {
        const det = document.createElement("details");
        det.className = "clean-disclosure";
        det.innerHTML = `
          <summary>
            <span>${escapeHtml(tip.title)}</span>
            <span class="mono-inline">${escapeHtml(tip.card_id)} · ${escapeHtml(tip.score)}</span>
          </summary>
          <div class="disc-body">${escapeHtml(tip.recommended_solutions || "")}</div>
        `;
        pbList.appendChild(det);
      });
    } else {
      pbBlock.classList.add("hidden");
    }

    // 01 总纲对齐属性行
    $("alignDiffText").innerHTML = linkifyEvidenceRefs(ga.difficulty_distribution_comment || "—");
    $("alignCompareText").innerHTML = linkifyEvidenceRefs(ga.master_plan_comparison || "—");
    $("alignTweakText").innerHTML = linkifyEvidenceRefs(ga.master_plan_tweak_suggestion || "—");

    // 02 时间轴 & GOOD/BAD
    $("timelineList").innerHTML = (rep.today_objective_timeline || [])
      .map((item) => `<li>${linkifyEvidenceRefs(item)}</li>`)
      .join("");

    const gb = rep.good_and_bad_summary || {};
    $("goodList").innerHTML = (gb.good || [])
      .map((g) => `<li>${linkifyEvidenceRefs(g)}</li>`)
      .join("");
    $("badList").innerHTML = (gb.bad || [])
      .map((b) => `<li>${linkifyEvidenceRefs(b)}</li>`)
      .join("");

    // 03 核心错因四分流扁平条目
    const mistakes = rep.mistake_diagnoses || [];
    $("mistakeCountTag").textContent = `${mistakes.length} 项诊断`;
    const mContainer = $("mistakeCardsContainer");
    mContainer.innerHTML = "";
    if (!mistakes.length) {
      mContainer.innerHTML = `<div class="subtle-note">今日以进度跟进为主，无新增典型错题卡点。</div>`;
    } else {
      mistakes.forEach((m) => {
        const evHtml = (m.evidence_pages || []).map((p) => linkifyEvidenceRefs(`[${p}]`)).join(" ");
        const row = document.createElement("div");
        row.className = "mistake-row";
        row.innerHTML = `
          <div class="mistake-row-top">
            <div class="mistake-row-title">
              <span>${escapeHtml(m.topic_model)}</span>
              ${evHtml}
            </div>
            <div class="mistake-tags">
              <span class="tag-mono">${escapeHtml(m.subject)} · ${escapeHtml(m.difficulty)}</span>
              <span class="badge-quiet warn">${escapeHtml(m.error_category)}</span>
              <button class="text-action btn-distill-single">沉淀入库</button>
            </div>
          </div>
          <div class="mistake-lines">
            <div><strong>卡点步骤</strong>${linkifyEvidenceRefs(m.specific_stuck_step)}</div>
            <div><strong>拆解讲法</strong>${linkifyEvidenceRefs(m.teacher_method_used)}</div>
            <div><strong>掌握研判</strong>${escapeHtml(m.student_mastery_verdict)}</div>
          </div>
        `;
        row.querySelector(".btn-distill-single").addEventListener("click", () => {
          openManualDistillFromMistake(m);
        });
        mContainer.appendChild(row);
      });
    }

    // 04 明日推进清单
    const tasksEl = $("tomorrowTasksList");
    tasksEl.innerHTML = (rep.tomorrow_top_tasks || [])
      .map((t) => `<li><span>${escapeHtml(t)}</span></li>`)
      .join("");
    renderMathInContainer(tasksEl);

    // 05 变式巩固题
    const vContainer = $("variantCardsContainer");
    vContainer.innerHTML = "";
    const variants = rep.variant_problems || [];
    if (!variants.length) {
      vContainer.innerHTML = `<div class="subtle-note">今日无理科变式巩固题。</div>`;
    } else {
      variants.forEach((vp, idx) => {
        const checked = state.selectedVariantIds.has(vp.problem_id) ? "checked" : "";
        const wrap = document.createElement("div");
        wrap.className = "vp-block";
        wrap.innerHTML = `
          <div class="vp-top">
            <label class="inline-check" style="margin-left:0; font-weight:600; font-size:13.2px; color:var(--ink);">
              <input type="checkbox" class="vp-select-chk" data-vp-id="${escapeHtml(vp.problem_id)}" ${checked} />
              <span>变式 ${idx + 1} · ${escapeHtml(vp.subject)} (${escapeHtml(vp.difficulty)}) · ${escapeHtml(vp.target_topic)}</span>
            </label>
            <span class="badge-quiet ${vp.verified_passed ? "ok" : "warn"}">${vp.verified_passed ? "Verifier 已核验" : "待复核"}</span>
          </div>
          <div class="vp-body-q"></div>
          <details class="vp-sol-details">
            <summary>查看解答步骤与独立验算记录</summary>
            <div class="vp-sol-content"></div>
            <div class="vp-audit-note">AUDIT: ${escapeHtml(vp.verifier_notes || "")}</div>
          </details>
        `;
        renderMarkdownWithMath(wrap.querySelector(".vp-body-q"), vp.question_latex);
        renderMarkdownWithMath(wrap.querySelector(".vp-sol-content"), vp.solution_steps_latex);

        wrap.querySelector(".vp-select-chk").addEventListener("change", (ev) => {
          if (ev.target.checked) {
            state.selectedVariantIds.add(vp.problem_id);
          } else {
            state.selectedVariantIds.delete(vp.problem_id);
          }
          refreshStudentShareCardPreview();
        });
        vContainer.appendChild(wrap);
      });
    }

    // 06 学生导学文案与长图预览
    $("studentDraftTextarea").value = rep.student_facing_message_draft || "";
    refreshStudentShareCardPreview();

    // 右侧 Copilot 对话历史
    renderDiscussionThread(rep.discussion_turns || []);

    bindEvidenceClicks($("reportContentScroll"));
  }

  function refreshStudentShareCardPreview() {
    if (!state.currentReportData) return;
    const rep = state.currentReportData.report;
    const draftText = $("studentDraftTextarea").value || "";
    const includeVariants = $("chkIncludeVariantsInCard").checked;

    $("shareCardTitle").textContent = `${rep.student_name} · 明日伴学推进指引`;
    $("shareCardSub").textContent = `复盘基准日 ${rep.teaching_date} · 精准提分规划对齐`;
    $("shareCardDateFoot").textContent = new Date().toLocaleDateString("zh-CN");

    const bodyEl = $("shareCardMessageBody");
    bodyEl.textContent = draftText.trim();
    renderMathInContainer(bodyEl);

    const tasksBox = $("shareCardTasksBox");
    const tasks = rep.tomorrow_top_tasks || [];
    if (tasks.length) {
      tasksBox.classList.remove("hidden");
      tasksBox.innerHTML = `
        <h5>明日核心推进清单（聚焦 ${tasks.length} 项）</h5>
        <ol>${tasks.map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ol>
      `;
      renderMathInContainer(tasksBox);
    } else {
      tasksBox.classList.add("hidden");
    }

    const vpBox = $("shareCardVariantsBox");
    vpBox.innerHTML = "";
    const chosenVps = (rep.variant_problems || []).filter((v) =>
      state.selectedVariantIds.has(v.problem_id)
    );

    if (includeVariants && chosenVps.length) {
      vpBox.classList.remove("hidden");
      const titleH5 = document.createElement("h5");
      titleH5.textContent = `针对性变式巩固（${chosenVps.length} 题）`;
      vpBox.appendChild(titleH5);

      chosenVps.forEach((vp, i) => {
        const item = document.createElement("div");
        item.className = "share-vp-box";
        item.innerHTML = `
          <div class="share-vp-tag">变式巩固 ${i + 1} · ${escapeHtml(vp.subject)} (${escapeHtml(vp.difficulty)}) · ${escapeHtml(vp.target_topic)}</div>
          <div class="share-vp-q"></div>
        `;
        renderMarkdownWithMath(item.querySelector(".share-vp-q"), vp.question_latex);
        vpBox.appendChild(item);
      });
    } else {
      vpBox.classList.add("hidden");
    }
  }

  function bindEvidenceClicks(rootEl) {
    if (!rootEl) return;
    rootEl.querySelectorAll(".ev-link").forEach((el) => {
      el.addEventListener("click", () => {
        openScreenshotModal(el.getAttribute("data-ev-page"));
      });
    });
  }

  function openScreenshotModal(targetLabel = null) {
    const shots = state.currentReportData?.screenshots || [];
    if (!shots.length) {
      showToast("当前报告未关联本地原群分屏截图");
      return;
    }
    const strip = $("screenshotThumbStrip");
    strip.innerHTML = "";

    let initialShot = shots[0];
    if (targetLabel) {
      const found = shots.find((s) => s.label === targetLabel);
      if (found) initialShot = found;
    }

    function activateShot(shot) {
      $("modalScreenshotTitle").textContent = `${shot.label} · ${shot.filename}`;
      $("screenshotMainImg").src = shot.url;
      strip.querySelectorAll(".shot-tab").forEach((b) => {
        b.classList.toggle("active", b.dataset.label === shot.label);
      });
    }

    shots.forEach((s) => {
      const btn = document.createElement("button");
      btn.className = "shot-tab";
      btn.dataset.label = s.label;
      btn.textContent = s.label;
      btn.addEventListener("click", () => activateShot(s));
      strip.appendChild(btn);
    });

    openModal("modalScreenshot");
    activateShot(initialShot);
  }

  // ==================== 右侧 Copilot 商议与归档 ====================

  function renderDiscussionThread(turns) {
    const box = $("discussionThread");
    if (!turns || !turns.length) {
      box.innerHTML = `
        <div class="copilot-empty">
          直接输入修订意见（如调整任务量、补充课堂背景、微调变式题难度），AI 将即时更新左侧文档并自动沉淀长期纠偏偏好。
        </div>
      `;
      return;
    }
    box.innerHTML = "";
    turns.forEach((t) => {
      const div = document.createElement("div");
      if (t.role === "teacher") {
        div.className = "msg-user";
        div.textContent = t.content;
      } else {
        div.className = "msg-agent";
        div.innerHTML = `
          <div class="msg-meta">AI 助教 · ${escapeHtml(t.time || "")}</div>
          <div>${escapeHtml(t.content)}</div>
        `;
      }
      box.appendChild(div);
    });
    box.scrollTop = box.scrollHeight;
  }

  function renderSnapshotSelect(snapshots) {
    const sel = $("snapshotSelect");
    sel.innerHTML = `<option value="">快照回滚 (${snapshots.length})</option>`;
    [...snapshots].reverse().forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.snapshot_id;
      opt.textContent = `${s.created_at.slice(5, 16)} · ${s.snapshot_id}`;
      sel.appendChild(opt);
    });
  }

  async function handleSendDiscussion() {
    if (!state.currentSlug || !state.currentReportDate) {
      showToast("请先选择一份每日复盘文档");
      return;
    }
    const msg = $("discussInput").value.trim();
    if (!msg) return;

    setLoading(true, "正在修订复盘文档...", "同步检测长期纠偏规则");
    try {
      const res = await apiFetch(
        `/api/students/${encodeURIComponent(state.currentSlug)}/reports/${encodeURIComponent(state.currentReportDate)}/discuss`,
        { method: "POST", json: { message: msg } }
      );
      $("discussInput").value = "";
      state.currentReportData.report = res.report;
      state.currentReportData.markdown = res.markdown;
      renderReportWorkspace(state.currentReportData);

      if (res.new_correction_rule) {
        showToast(`已习得长期纠偏规则：${res.new_correction_rule.correct_judgment}`);
        const detail = await apiFetch(`/api/students/${encodeURIComponent(state.currentSlug)}`);
        state.currentDetail = detail;
        renderMasterPlanTab(detail);
      } else {
        showToast("文档已按商议意见更新");
      }
    } catch (err) {
      showToast(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function handleConfirmArchive() {
    if (!state.currentSlug || !state.currentReportDate) {
      showToast("当前没有可归档的复盘文档");
      return;
    }
    const distill = $("chkDistillPlaybook").checked;
    const planNote = $("inputMasterPlanNote").value.trim();

    setLoading(
      true,
      "正在归档并留存版本快照...",
      distill ? "同步脱敏蒸馏至共性教研库" : "正在写入本地档案库"
    );
    try {
      const res = await apiFetch(
        `/api/students/${encodeURIComponent(state.currentSlug)}/reports/${encodeURIComponent(state.currentReportDate)}/confirm`,
        {
          method: "POST",
          json: {
            distill_to_playbook: distill,
            apply_master_plan_note: planNote || null,
          },
        }
      );
      $("inputMasterPlanNote").value = "";
      state.currentReportData.report = res.report;
      state.currentReportData.markdown = res.markdown;
      renderReportWorkspace(state.currentReportData);

      const outcomes = res.distill_outcomes || [];
      showToast(
        outcomes.length
          ? `已确认归档，共性教研库同步更新 ${outcomes.length} 项`
          : `已确认归档（快照 ${res.snapshot_id}）`
      );
      await loadStudents(state.currentSlug);
      await loadPlaybookCards();
    } catch (err) {
      showToast(err.message);
    } finally {
      setLoading(false);
    }
  }

  // ==================== TAB 2: 总纲与图谱 ====================

  function renderMasterPlanTab(detail) {
    const p = detail.profile;
    $("planViewStudentTitle").textContent = `${p.student_name} · 提分总规划基线与学情图谱`;
    $("planViewCoreStrategy").textContent = p.core_strategy
      ? p.core_strategy
      : `${p.region_subjects || "高中"} · 重点突破：${(p.focus_subjects || []).join("、")}`;
    $("planVersionTag").textContent = p.current_plan_version || "v1.0";
    $("planCurVerInline").textContent = p.current_plan_version || "v1.0";

    renderMarkdownWithMath($("planV1Rendered"), detail.master_plan_v1_0 || "*暂无 v1.0 基线文档*");
    renderMarkdownWithMath($("planCurrentRendered"), detail.master_plan_current || "*暂无当前执行版文档*");

    const cgBox = $("conceptGraphList");
    const nodes = detail.concept_graph || [];
    cgBox.innerHTML = !nodes.length
      ? `<div class="subtle-note">暂无薄弱节点（确认归档复盘后自动合并）</div>`
      : nodes
          .map(
            (n) => `
          <div class="clean-row-item">
            <div style="display:flex; justify-content:space-between; font-weight:560;">
              <span>[${escapeHtml(n.subject)}] ${escapeHtml(n.module_topic)}</span>
              <span class="mono-inline">${n.occurrence_count}x</span>
            </div>
            <div class="subtle-note">${escapeHtml(n.specific_symptom)}</div>
          </div>
        `
          )
          .join("");

    const corrBox = $("correctionRulesList");
    const rules = detail.corrections || [];
    corrBox.innerHTML = !rules.length
      ? `<div class="subtle-note">暂无纠偏规则</div>`
      : [...rules]
          .reverse()
          .map(
            (r) => `
          <div class="clean-row-item">
            <div style="font-weight:560;">${escapeHtml(r.scenario)} <span class="mono-inline">${escapeHtml(r.created_at)}</span></div>
            <div class="subtle-note">${escapeHtml(r.correct_judgment)}</div>
          </div>
        `
          )
          .join("");

    const examBox = $("examMilestonesTable");
    const exams = detail.exam_milestones || [];
    examBox.innerHTML = !exams.length
      ? `<div class="subtle-note">暂无实考记录</div>`
      : [...exams]
          .reverse()
          .map((e) => {
            const subjPairs = Object.entries(e.subject_scores || {})
              .map(([k, v]) => `${k} ${v}`)
              .join(" · ");
            return `
            <div class="clean-row-item">
              <div style="display:flex; justify-content:space-between; font-weight:560;">
                <span>${escapeHtml(e.exam_date)} · ${escapeHtml(e.exam_name)}</span>
                <span class="mono-inline">${e.total_score} 分</span>
              </div>
              ${subjPairs ? `<div class="subtle-note">${escapeHtml(subjPairs)}</div>` : ""}
            </div>
          `;
          })
          .join("");
  }

  // ==================== TAB 3: 跨学生共性教研库 ====================

  async function loadPlaybookCards() {
    const data = await apiFetch(
      `/api/playbook/cards?subject=${encodeURIComponent(state.playbookSubject)}`
    );
    state.playbookCards = data.cards || [];
    state.playbookStats = data.stats || {};
    $("navPlaybookBadge").textContent = String(state.playbookStats.total_cards || 0);
    renderPlaybookStats(state.playbookStats);
    renderPlaybookGrid(
      state.playbookCards.map((c) => ({ card: c, hybrid_score: null, match_reason: "" }))
    );
  }

  function renderPlaybookStats(stats) {
    $("playbookStatsBar").innerHTML = `
      <div class="stat-pair"><div class="stat-v">${stats.total_cards || 0}</div><div class="stat-k">共性问题卡</div></div>
      <div class="stat-pair"><div class="stat-v">${stats.total_branches || 0}</div><div class="stat-k">解法分支</div></div>
      <div class="stat-pair"><div class="stat-v">${stats.total_hits || 0}</div><div class="stat-k">累计复用</div></div>
    `;
  }

  function renderPlaybookGrid(hitWrappers) {
    const grid = $("playbookCardsGrid");
    grid.innerHTML = "";
    if (!hitWrappers.length) {
      grid.innerHTML = `<div class="subtle-note">未检索到匹配的共性问题卡。</div>`;
      return;
    }

    hitWrappers.forEach((item) => {
      const c = item.card;
      const div = document.createElement("div");
      div.className = "pb-item";

      const rightBadge =
        item.hybrid_score !== null && item.hybrid_score !== undefined
          ? `<span class="badge-quiet ok">匹配度 ${Number(item.hybrid_score).toFixed(2)}</span>`
          : `<span class="mono-inline">命中 ${c.total_hits}</span>`;

      const entitiesHtml = (c.low_level_entities || [])
        .map((e) => `<span class="tag-mono">${escapeHtml(e)}</span>`)
        .join("");

      const branchesHtml = (c.solutions || [])
        .map(
          (s) => `
          <div class="pb-sol-block">
            <div class="pb-sol-head">
              <span>${escapeHtml(s.version)} · ${escapeHtml(s.method_title)}</span>
              <span class="mono-inline">${escapeHtml(s.applicable_student_tier)}</span>
            </div>
            <div class="pb-sol-text">${escapeHtml(s.teaching_steps)}</div>
            ${
              s.verification_action
                ? `<div class="subtle-note" style="margin-top:4px;">检验：${escapeHtml(s.verification_action)}</div>`
                : ""
            }
          </div>
        `
        )
        .join("");

      div.innerHTML = `
        <div class="pb-item-head">
          <div style="display:flex; gap:8px; align-items:center;">
            <span class="badge-quiet">${escapeHtml(c.subject)}</span>
            <span class="mono-inline">${escapeHtml(c.card_id)}</span>
          </div>
          ${rightBadge}
        </div>
        <div class="pb-item-title">${escapeHtml(c.title)}</div>
        <div class="subtle-note">模型：${escapeHtml(c.high_level_concept)}</div>
        <div class="pb-tags">${entitiesHtml}</div>
        <div style="font-size:12.8px; color:var(--ink-secondary);">${escapeHtml(c.typical_symptom)}</div>
        <div>${branchesHtml}</div>
        <div style="display:flex; justify-content:flex-end; margin-top:4px;">
          <button class="text-action btn-append-branch">+ 追加解法 v${(c.solutions || []).length + 1}</button>
        </div>
      `;

      renderMathInContainer(div);
      div.querySelector(".btn-append-branch").addEventListener("click", () => {
        openEvolveModalForExistingCard(c);
      });
      grid.appendChild(div);
    });
  }

  function openEvolveModalForExistingCard(card) {
    $("evolveCardId").value = card.card_id;
    $("modalEvolveTitle").textContent = `追加解法 v${(card.solutions || []).length + 1} · ${card.title}`;
    $("evolveNewCardFields").classList.add("hidden");
    $("evolveMethodTitle").value = "";
    $("evolveTier").value = "";
    $("evolveSteps").value = "";
    $("evolveVerify").value = "";
    openModal("modalEvolvePlaybook");
  }

  function openManualDistillFromMistake(mistake) {
    $("evolveCardId").value = "";
    $("modalEvolveTitle").textContent = "沉淀卡点至共性教研库";
    $("evolveNewCardFields").classList.remove("hidden");
    $("evolveSubject").value = mistake.subject || "物理";
    $("evolveConcept").value = mistake.topic_model || "";
    $("evolveTitle").value = mistake.topic_model || "";
    $("evolveEntities").value = mistake.topic_model || "";
    $("evolveSymptom").value = mistake.specific_stuck_step || "";
    $("evolveMethodTitle").value = `${mistake.topic_model}拆解法`;
    $("evolveTier").value = `${mistake.difficulty || "中档"}学生`;
    $("evolveSteps").value = mistake.teacher_method_used || "";
    $("evolveVerify").value = mistake.student_mastery_verdict || "";
    openModal("modalEvolvePlaybook");
  }

  // ==================== TAB 4: 设置 ====================

  async function loadSettingsTab() {
    const [s, sched] = await Promise.all([
      apiFetch("/api/settings"),
      apiFetch("/api/scheduler/status"),
    ]);
    $("apiKeyMaskLabel").textContent = s.has_api_key
      ? `已就绪 (${s.zhipu_api_key_masked})`
      : "未配置";
    $("setApiKey").value = "";
    $("setBaseUrl").value = s.llm_base_url || "";
    $("setVlmModel").value = s.vlm_model_name || "glm-4.6v";
    $("setReasoningModel").value = s.reasoning_model_name || "glm-4.7";
    $("setEmbeddingModel").value = s.embedding_model_name || "embedding-3";

    renderSchedulerStatus(sched);
  }

  function renderSchedulerStatus(sched) {
    const cfg = sched.config || {};
    $("chkSchedulerEnabled").checked = Boolean(cfg.enabled);
    $("inputCronHour").value = cfg.cron_hour ?? 1;
    $("inputCronMinute").value = cfg.cron_minute ?? 5;
    $("selectCronPlatform").value = cfg.platform || "wecom";
    $("chkFallbackWechat").checked = cfg.auto_fallback_wechat !== false;
    $("chkWatchInbox").checked = cfg.watch_inbox !== false;

    $("schedulerNextRunTag").textContent = sched.next_run_time
      ? `下次运行 ${sched.next_run_time}`
      : cfg.enabled
      ? `每日 ${String(cfg.cron_hour ?? 1).padStart(2, "0")}:${String(cfg.cron_minute ?? 5).padStart(2, "0")}`
      : "未启用定时";

    const lr = sched.last_run || {};
    if (lr.finished_at) {
      $("schedulerLastRunSummary").textContent =
        `最近批量执行 (${lr.finished_at})：教学日 ${lr.teaching_date} · 成功 ${lr.success_count} 人 / 跳过 ${lr.skipped_count} 人 / 异常 ${lr.error_count} 人`;
    } else {
      $("schedulerLastRunSummary").textContent = "最近批量执行记录：暂无";
    }
  }

  async function triggerBatchRunAll() {
    setLoading(
      true,
      "正在依次自动巡检全部在读学生群聊...",
      "桌面窗口自动翻页与多模态诊断期间请暂勿移动鼠标"
    );
    try {
      await apiFetch("/api/scheduler/run-all", {
        method: "POST",
        json: { blocking: false, use_existing_batches: false },
      });
      // 轮询后台批量任务直至完成
      while (true) {
        await new Promise((r) => setTimeout(r, 1800));
        const st = await apiFetch("/api/scheduler/status");
        if (st.is_running) {
          $("loadingSub").textContent = st.current_student
            ? `正在处理：${st.current_student}（请勿晃动鼠标）`
            : "正在串行巡检中...";
        } else {
          renderSchedulerStatus(st);
          const lr = st.last_run || {};
          showToast(
            `批量复盘完成：成功 ${lr.success_count ?? 0} 人，跳过 ${lr.skipped_count ?? 0} 人`
          );
          break;
        }
      }
      await loadStudents(state.currentSlug);
    } catch (err) {
      showToast(err.message);
    } finally {
      setLoading(false);
    }
  }

  async function probeDesktopClients() {
    const box = $("clientStatusCards");
    box.innerHTML = `<div class="client-row"><span class="subtle-note">正在探测桌面客户端窗口...</span></div>`;
    try {
      const c = await apiFetch("/api/system/clients");
      box.innerHTML = `
        <div class="client-row">
          <span>企业微信 5.0（主力通道）</span>
          <span class="badge-quiet ${c.wecom.available ? "ok" : ""}">${c.wecom.available ? "在线" : "未打开窗口"}</span>
        </div>
        <div class="client-row">
          <span>个人微信（备用通道）</span>
          <span class="badge-quiet ${c.wechat.available ? "ok" : ""}">${c.wechat.available ? "在线" : "未打开窗口"}</span>
        </div>
      `;
    } catch (e) {
      box.innerHTML = `<div class="client-row"><span class="subtle-note">探测异常：${escapeHtml(e.message)}</span></div>`;
    }
  }

  // ==================== 事件绑定 ====================

  function bindAllEvents() {
    // 导航切换
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        state.activeTab = target;
        document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-view").forEach((v) =>
          v.classList.toggle("active", v.id === `tab-${target}`)
        );
        updateBreadcrumbs();
        if (target === "settings") {
          loadSettingsTab();
          probeDesktopClients();
        } else if (target === "playbook") {
          loadPlaybookCards();
        }
      });
    });

    // 浅色/深色主题切换 (Codex Light <-> Antigravity Dark)
    $("btnToggleTheme").addEventListener("click", () => {
      applyTheme(state.theme === "dark" ? "light" : "dark");
    });

    // 右侧 Copilot 抽屉展开/收起
    $("btnToggleCopilot").addEventListener("click", () => {
      state.copilotOpen = !state.copilotOpen;
      $("copilotDrawer").classList.toggle("hidden", !state.copilotOpen);
      $("btnToggleCopilot").classList.toggle("active", state.copilotOpen);
    });

    // 弹窗关闭
    document.querySelectorAll("[data-close]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.getAttribute("data-close")));
    });

    // 学生过滤
    document.querySelectorAll("[data-stu-filter]").forEach((seg) => {
      seg.addEventListener("click", () => {
        state.studentFilter = seg.dataset.stuFilter;
        document.querySelectorAll("[data-stu-filter]").forEach((s) => s.classList.toggle("active", s === seg));
        renderStudentList();
      });
    });

    // 复盘日期切换
    $("reportDateSelect").addEventListener("change", (e) => {
      const d = e.target.value;
      if (d && state.currentSlug) loadDailyReport(state.currentSlug, d);
    });

    // 窗口置顶
    $("btnPinWindow").addEventListener("click", async () => {
      const nextPin = !state.windowPinned;
      try {
        await apiFetch("/api/window/topmost", { method: "POST", json: { pinned: nextPin } });
        state.windowPinned = nextPin;
        $("btnPinWindow").classList.toggle("pinned", nextPin);
        showToast(nextPin ? "窗口已置顶" : "已取消窗口置顶");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("btnViewScreenshots").addEventListener("click", () => openScreenshotModal());

    // 巡检复盘 / 重跑批次
    function openCollectDialog(defaultMode = "ui_wecom") {
      if (!state.currentDetail) {
        showToast("请先选择一位学生");
        return;
      }
      const p = state.currentDetail.profile;
      $("collectStudentLabel").textContent = `${p.student_name} · ${p.chat_group_name || "未绑定群聊"}`;
      $("collectTeachingDate").value = state.currentReportDate || defaultTeachingDateISO();

      const batches = state.currentDetail.raw_batches || [];
      $("collectBatchSelect").innerHTML = batches.length
        ? batches
            .map((b) => `<option value="${escapeHtml(b.filename)}">${escapeHtml(b.filename)} (${escapeHtml(b.modified_at)})</option>`)
            .join("")
        : `<option value="">无本地批次</option>`;

      $("collectModeSelect").value = defaultMode;
      $("existingBatchGroup").classList.toggle("hidden", defaultMode !== "existing_batch");
      openModal("modalCollect");
    }

    $("btnQuickCollect").addEventListener("click", () => openCollectDialog("ui_wecom"));
    $("btnReanalyzeBatch").addEventListener("click", () => openCollectDialog("existing_batch"));

    $("collectModeSelect").addEventListener("change", (e) => {
      $("existingBatchGroup").classList.toggle("hidden", e.target.value !== "existing_batch");
    });

    $("btnConfirmStartCollect").addEventListener("click", async () => {
      const modeVal = $("collectModeSelect").value;
      const tDate = $("collectTeachingDate").value || defaultTeachingDateISO();
      const body = {
        mode: modeVal === "existing_batch" ? "existing_batch" : "ui_collect",
        platform: modeVal === "ui_wechat" ? "wechat" : "wecom",
        batch_filename: modeVal === "existing_batch" ? $("collectBatchSelect").value || null : null,
        teaching_date: tDate,
      };
      closeModal("modalCollect");
      setLoading(
        true,
        modeVal === "existing_batch" ? "正在多模态精读截图并验算变式题..." : "正在巡检桌面窗口并生成复盘...",
        modeVal === "existing_batch" ? "约需 25–50 秒" : "桌面翻页期间（5–15 秒）请暂勿移动鼠标"
      );
      try {
        const res = await apiFetch(
          `/api/students/${encodeURIComponent(state.currentSlug)}/collect-and-analyze`,
          { method: "POST", json: body }
        );
        await loadStudents(state.currentSlug);
        $("reportDateSelect").value = res.report.teaching_date;
        state.currentReportDate = res.report.teaching_date;
        state.currentReportData = res;
        state.selectedVariantIds = new Set((res.report.variant_problems || []).map((v) => v.problem_id));
        renderReportWorkspace(res);
        showToast("今日复盘文档已生成");
      } catch (err) {
        showToast(err.message);
      } finally {
        setLoading(false);
      }
    });

    // 导入文件/图片
    $("btnEmergencyUpload").addEventListener("click", () => {
      if (!state.currentSlug) return;
      $("uploadTeachingDate").value = defaultTeachingDateISO();
      $("inputEmergencyFiles").value = "";
      openModal("modalEmergencyUpload");
    });

    $("btnSubmitEmergencyUpload").addEventListener("click", async () => {
      const files = $("inputEmergencyFiles").files;
      if (!files || !files.length) {
        showToast("请选择要导入的文件或图片");
        return;
      }
      const fd = new FormData();
      Array.from(files).forEach((f) => fd.append("files", f));
      fd.append("teaching_date", $("uploadTeachingDate").value || defaultTeachingDateISO());

      closeModal("modalEmergencyUpload");
      setLoading(true, "正在解析导入内容并生成诊断...", "请稍候");
      try {
        const res = await apiFetch(
          `/api/students/${encodeURIComponent(state.currentSlug)}/inbox-upload`,
          { method: "POST", body: fd }
        );
        await loadStudents(state.currentSlug);
        state.currentReportDate = res.report.teaching_date;
        state.currentReportData = res;
        state.selectedVariantIds = new Set((res.report.variant_problems || []).map((v) => v.problem_id));
        renderReportWorkspace(res);
        showToast("导入复盘已完成");
      } catch (err) {
        showToast(err.message);
      } finally {
        setLoading(false);
      }
    });

    // 新生成档
    $("btnOnboardStudent").addEventListener("click", () => {
      $("inputOnboardFile").value = "";
      $("inputOnboardGroup").value = "";
      $("inputOnboardAliases").value = "";
      openModal("modalOnboard");
    });

    $("btnSubmitOnboard").addEventListener("click", async () => {
      const f = $("inputOnboardFile").files?.[0];
      if (!f) {
        showToast("请选择总规划文档");
        return;
      }
      const fd = new FormData();
      fd.append("file", f);
      fd.append("chat_group_name", $("inputOnboardGroup").value.trim());
      fd.append("wechat_aliases", $("inputOnboardAliases").value.trim());
      fd.append("status", "active");

      closeModal("modalOnboard");
      setLoading(true, "正在解析总规划并锁定 v1.0 基线...", "");
      try {
        const res = await apiFetch("/api/students/onboard", { method: "POST", body: fd });
        showToast(`已为 ${res.profile.student_name} 完成建档`);
        await loadStudents(res.profile.slug);
      } catch (err) {
        showToast(err.message);
      } finally {
        setLoading(false);
      }
    });

    // 编辑学生档案
    $("btnEditStudentMeta").addEventListener("click", () => {
      if (!state.currentDetail) return;
      const p = state.currentDetail.profile;
      $("editStuGroup").value = p.chat_group_name || "";
      $("editStuAliases").value = (p.wechat_aliases || []).join(", ");
      $("editStuBaseScore").value = p.baseline_total_score ?? "";
      $("editStuShortScore").value = p.short_term_target_score ?? "";
      $("editStuLongScore").value = p.long_term_target_score ?? "";
      $("editStuStatus").value = p.status || "active";
      openModal("modalEditStudent");
    });

    $("btnSaveStudentMeta").addEventListener("click", async () => {
      const aliases = $("editStuAliases")
        .value.split(/[,，、;；]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const numOrNull = (v) => (v === "" ? null : Number(v));

      try {
        await apiFetch(`/api/students/${encodeURIComponent(state.currentSlug)}`, {
          method: "PATCH",
          json: {
            chat_group_name: $("editStuGroup").value.trim(),
            wechat_aliases: aliases,
            baseline_total_score: numOrNull($("editStuBaseScore").value),
            short_term_target_score: numOrNull($("editStuShortScore").value),
            long_term_target_score: numOrNull($("editStuLongScore").value),
            status: $("editStuStatus").value,
          },
        });
        closeModal("modalEditStudent");
        showToast("学生设置已更新");
        await loadStudents(state.currentSlug);
      } catch (err) {
        showToast(err.message);
      }
    });

    // 录入成绩
    function openExamDialog() {
      if (!state.currentSlug) return;
      $("inputExamDate").value = new Date().toISOString().slice(0, 10);
      $("inputExamName").value = "";
      $("inputExamTotal").value = "";
      $("inputExamSubjects").value = "";
      $("inputExamNotes").value = "";
      openModal("modalExam");
    }
    $("btnQuickLogExam").addEventListener("click", openExamDialog);
    $("btnAddExamInTab").addEventListener("click", openExamDialog);

    $("btnSubmitExam").addEventListener("click", async () => {
      const total = Number($("inputExamTotal").value);
      const name = $("inputExamName").value.trim() || "阶段测验";
      if (!total || isNaN(total)) {
        showToast("请输入有效的实考总分");
        return;
      }
      const subjScores = {};
      $("inputExamSubjects")
        .value.split(/[,，;；]+/)
        .forEach((pair) => {
          const [k, v] = pair.split(/[:：]/);
          if (k && v && !isNaN(Number(v.trim()))) subjScores[k.trim()] = Number(v.trim());
        });

      try {
        await apiFetch(`/api/students/${encodeURIComponent(state.currentSlug)}/exams`, {
          method: "POST",
          json: {
            exam_date: $("inputExamDate").value || new Date().toISOString().slice(0, 10),
            exam_name: name,
            total_score: total,
            subject_scores: subjScores,
            notes: $("inputExamNotes").value.trim(),
          },
        });
        closeModal("modalExam");
        showToast("成绩记录已保存");
        await selectStudent(state.currentSlug);
      } catch (err) {
        showToast(err.message);
      }
    });

    // 学生导学底稿与 PNG 卡片导出
    $("studentDraftTextarea").addEventListener("input", refreshStudentShareCardPreview);
    $("chkIncludeVariantsInCard").addEventListener("change", refreshStudentShareCardPreview);

    $("btnSaveDraftManual").addEventListener("click", async () => {
      if (!state.currentSlug || !state.currentReportDate) return;
      try {
        const res = await apiFetch(
          `/api/students/${encodeURIComponent(state.currentSlug)}/reports/${encodeURIComponent(state.currentReportDate)}/update-draft`,
          { method: "POST", json: { student_facing_message_draft: $("studentDraftTextarea").value } }
        );
        state.currentReportData.report = res.report;
        state.currentReportData.markdown = res.markdown;
        showToast("导学文案已保存");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("btnCopyStudentText").addEventListener("click", async () => {
      if (!state.currentReportData) return;
      const rep = state.currentReportData.report;
      let text = ($("studentDraftTextarea").value || "").trim();
      if ($("chkIncludeVariantsInCard").checked) {
        const chosen = (rep.variant_problems || []).filter((v) =>
          state.selectedVariantIds.has(v.problem_id)
        );
        if (chosen.length) {
          text +=
            "\n\n【针对性变式巩固】\n" +
            chosen
              .map((v, i) => `${i + 1}. [${v.subject}] ${normalizeLatexText(v.question_latex)}`)
              .join("\n\n");
        }
      }
      try {
        await navigator.clipboard.writeText(text);
        showToast("已复制到剪贴板");
      } catch (_) {
        $("studentDraftTextarea").select();
        document.execCommand("copy");
        showToast("已复制到剪贴板");
      }
    });

    $("btnExportPngCard").addEventListener("click", async () => {
      if (!state.currentReportData || typeof window.html2canvas !== "function") return;
      const disc = $("shareCardDisclosure");
      const wasOpen = disc.open;
      disc.open = true;

      const cardEl = $("studentShareCard");
      const rep = state.currentReportData.report;
      showToast("正在渲染导学长图...");
      try {
        const canvas = await window.html2canvas(cardEl, {
          scale: 2,
          backgroundColor: "#fcfbf9",
          useCORS: true,
        });
        const link = document.createElement("a");
        link.download = `${rep.student_name}_${rep.teaching_date}_明日伴学指引卡.png`;
        link.href = canvas.toDataURL("image/png");
        link.click();
        showToast("长图已下载");
      } catch (err) {
        showToast("导出失败：" + err.message);
      } finally {
        disc.open = wasOpen;
      }
    });

    // Copilot 快捷提示、发送与回滚
    document.querySelectorAll(".chip-ghost").forEach((chip) => {
      chip.addEventListener("click", () => {
        $("discussInput").value = chip.dataset.prompt;
        $("discussInput").focus();
      });
    });

    $("btnSendDiscuss").addEventListener("click", handleSendDiscussion);
    $("discussInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) handleSendDiscussion();
    });

    $("btnConfirmArchive").addEventListener("click", handleConfirmArchive);

    $("btnRollbackSnapshot").addEventListener("click", async () => {
      const snapId = $("snapshotSelect").value;
      if (!snapId || !state.currentSlug) {
        showToast("请先选择历史快照版本");
        return;
      }
      try {
        await apiFetch(`/api/students/${encodeURIComponent(state.currentSlug)}/rollback`, {
          method: "POST",
          json: { snapshot_id: snapId },
        });
        showToast(`已回滚至 ${snapId}`);
        await selectStudent(state.currentSlug);
      } catch (err) {
        showToast(err.message);
      }
    });

    // 修订总规划
    $("btnOpenPlanEditor").addEventListener("click", () => {
      if (!state.currentDetail) return;
      $("inputPlanRevisionNote").value = "";
      $("textareaMasterPlanMd").value = state.currentDetail.master_plan_current || "";
      openModal("modalEditMasterPlan");
    });

    $("btnSubmitMasterPlan").addEventListener("click", async () => {
      const md = $("textareaMasterPlanMd").value.trim();
      const note = $("inputPlanRevisionNote").value.trim() || "工作台修订总规划";
      if (!md) return;
      try {
        const res = await apiFetch(
          `/api/students/${encodeURIComponent(state.currentSlug)}/master-plan`,
          { method: "POST", json: { new_markdown: md, revision_note: note } }
        );
        closeModal("modalEditMasterPlan");
        showToast(`总规划已演进至 ${res.new_version}`);
        await selectStudent(state.currentSlug);
      } catch (err) {
        showToast(err.message);
      }
    });

    // 共性教研库过滤与检索
    document.querySelectorAll("[data-pb-subj]").forEach((pill) => {
      pill.addEventListener("click", () => {
        state.playbookSubject = pill.dataset.pbSubj;
        document.querySelectorAll("[data-pb-subj]").forEach((p) => p.classList.toggle("active", p === pill));
        $("imageSearchFeatureBanner").classList.add("hidden");
        loadPlaybookCards();
      });
    });

    async function runPlaybookTextSearch() {
      const q = $("playbookSearchInput").value.trim();
      $("imageSearchFeatureBanner").classList.add("hidden");
      if (!q) {
        await loadPlaybookCards();
        return;
      }
      try {
        const res = await apiFetch("/api/playbook/search", {
          method: "POST",
          json: { query: q, subject: state.playbookSubject, top_k: 8 },
        });
        renderPlaybookGrid(res.hits || []);
      } catch (err) {
        showToast(err.message);
      }
    }

    $("btnSearchPlaybook").addEventListener("click", runPlaybookTextSearch);
    $("playbookSearchInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") runPlaybookTextSearch();
    });
    $("btnResetPlaybookSearch").addEventListener("click", () => {
      $("playbookSearchInput").value = "";
      $("imageSearchFeatureBanner").classList.add("hidden");
      loadPlaybookCards();
    });

    $("inputPlaybookImageSearch").addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      const fd = new FormData();
      fd.append("file", file);
      fd.append("top_k", "5");

      setLoading(true, "正在提取题图模型并检索共性库...", "");
      try {
        const res = await apiFetch("/api/playbook/search-image", { method: "POST", body: fd });
        const banner = $("imageSearchFeatureBanner");
        banner.innerHTML = `<strong>题图特征：</strong>${escapeHtml(res.extracted_feature)}`;
        banner.classList.remove("hidden");
        renderPlaybookGrid(res.hits || []);
      } catch (err) {
        showToast(err.message);
      } finally {
        e.target.value = "";
        setLoading(false);
      }
    });

    $("btnNewPlaybookCard").addEventListener("click", () => {
      $("evolveCardId").value = "";
      $("modalEvolveTitle").textContent = "新建跨学生共性问题卡";
      $("evolveNewCardFields").classList.remove("hidden");
      $("evolveTitle").value = "";
      $("evolveConcept").value = "";
      $("evolveEntities").value = "";
      $("evolveSymptom").value = "";
      $("evolveMethodTitle").value = "";
      $("evolveTier").value = "";
      $("evolveSteps").value = "";
      $("evolveVerify").value = "";
      openModal("modalEvolvePlaybook");
    });

    $("btnSubmitEvolvePlaybook").addEventListener("click", async () => {
      const cid = $("evolveCardId").value.trim() || null;
      const methodTitle = $("evolveMethodTitle").value.trim();
      const steps = $("evolveSteps").value.trim();
      if (!methodTitle || !steps) {
        showToast("请填写解法名称与分步讲法");
        return;
      }
      const entities = $("evolveEntities")
        .value.split(/[,，、;；]+/)
        .map((s) => s.trim())
        .filter(Boolean);

      setLoading(true, "正在脱敏保存...", "");
      try {
        const res = await apiFetch("/api/playbook/evolve", {
          method: "POST",
          json: {
            card_id: cid,
            subject: $("evolveSubject").value,
            title: $("evolveTitle").value.trim(),
            high_level_concept: $("evolveConcept").value.trim(),
            low_level_entities: entities,
            typical_symptom: $("evolveSymptom").value.trim(),
            method_title: methodTitle,
            applicable_student_tier: $("evolveTier").value.trim(),
            teaching_steps: steps,
            verification_action: $("evolveVerify").value.trim(),
          },
        });
        closeModal("modalEvolvePlaybook");
        showToast(res.action === "appended_new_solution" ? `已追加 ${res.version}` : `卡片 ${res.card.card_id} 已入库`);
        await loadPlaybookCards();
      } catch (err) {
        showToast(err.message);
      } finally {
        setLoading(false);
      }
    });

    // 批量连跑与夜间定时设置 (M5)
    $("btnBatchRunAll").addEventListener("click", triggerBatchRunAll);
    $("btnRunBatchFromSettings").addEventListener("click", triggerBatchRunAll);
    $("btnSaveScheduler").addEventListener("click", async () => {
      const hr = Math.max(0, Math.min(23, Number($("inputCronHour").value) || 0));
      const mn = Math.max(0, Math.min(59, Number($("inputCronMinute").value) || 0));
      try {
        const res = await apiFetch("/api/scheduler/config", {
          method: "POST",
          json: {
            enabled: $("chkSchedulerEnabled").checked,
            cron_hour: hr,
            cron_minute: mn,
            platform: $("selectCronPlatform").value,
            auto_fallback_wechat: $("chkFallbackWechat").checked,
            watch_inbox: $("chkWatchInbox").checked,
          },
        });
        renderSchedulerStatus(res);
        showToast(res.config.enabled ? `已启用每日 ${String(hr).padStart(2, "0")}:${String(mn).padStart(2, "0")} 定时巡检` : "已保存调度设置（定时已关闭）");
      } catch (err) {
        showToast(err.message);
      }
    });

    // 设置保存
    $("btnRefreshClients").addEventListener("click", probeDesktopClients);
    $("btnSaveSettings").addEventListener("click", async () => {
      try {
        await apiFetch("/api/settings", {
          method: "POST",
          json: {
            zhipu_api_key: $("setApiKey").value.trim() || null,
            llm_base_url: $("setBaseUrl").value.trim(),
            vlm_model_name: $("setVlmModel").value.trim(),
            reasoning_model_name: $("setReasoningModel").value.trim(),
            embedding_model_name: $("setEmbeddingModel").value.trim(),
          },
        });
        showToast("配置已保存");
        await loadSettingsTab();
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  async function initApp() {
    applyTheme(state.theme);
    bindAllEvents();
    try {
      await Promise.all([loadStudents(), loadPlaybookCards()]);
    } catch (err) {
      showToast("加载异常：" + err.message);
    }
  }

  document.addEventListener("DOMContentLoaded", initApp);
})();
