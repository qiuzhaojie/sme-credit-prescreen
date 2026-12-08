/* ============================================================
   智能助手前端公共脚本
   详情页的「助手建议」与「智能助手」页面共用同一套渲染逻辑，
   数据全部来自 /api/agent/*（Mock API），前端不含任何业务判断。
   ============================================================ */
(function () {
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }

  /* 把 Agent 返回的结构化结果渲染成卡片内容：
     回答 → 置信度/工具 → 依据出处 → 待人工确认事项 */
  function render(d) {
    var conf = Math.round(d.confidence * 100);
    var tools = (d.tools_used || []).map(function (t) {
      return esc(t.tool) + (t.ok ? ' ✓' : ' ✗');
    }).join('、');
    var ev = (d.evidence || []).map(function (e) {
      return '<span class="chip chip-' + esc(e.source.toLowerCase()) + '">' +
        esc(e.source) + ' · ' + esc(e.id) + '</span>';
    }).join(' ');
    var todos = (d.human_review_items || []).map(function (t) {
      return '<li>' + esc(t.text) + '</li>';
    }).join('');

    return '' +
      '<div class="agent-answer">' + esc(d.answer) + '</div>' +
      '<div class="agent-meta">' +
      '<span title="' + esc(d.confidence_note || '') + '">' +
      esc(d.confidence_label || '置信度') +
      ' <b class="' + (d.confidence_level === 'low' ? 'low' : '') + '">' + conf + '%</b></span>' +
      '<span>' + (tools ? '调用工具：' + tools : '未调用工具') + '</span>' +
      (d.blocked ? '<span class="chip chip-warn">已拦截：' + esc(d.block_reason || '需人工判断') + '</span>' : '') +
      '</div>' +
      (ev ? '<div class="agent-meta">依据：' + ev + '</div>' : '') +
      (todos ? '<ul class="agent-todos">' + todos + '</ul>' : '');
  }

  function handle(res, box) {
    if (!res || res.code !== 0) {
      box.innerHTML = '<div class="banner banner-error">' + esc(res ? res.msg : '请求失败') + '</div>';
      return;
    }
    box.innerHTML = render(res.data);
  }

  window.AgentUI = {
    esc: esc,
    render: render,

    /* 针对某笔申请的一键建议（详情页用） */
    askAssist: function (appNo, agentId, box, btn) {
      box.innerHTML = '<div class="agent-loading">⏳ 助手正在读取本申请的数据并整理……</div>';
      if (btn) btn.disabled = true;
      return fetch('/api/agent/applications/' + encodeURIComponent(appNo) +
        '/assist?agent_id=' + encodeURIComponent(agentId))
        .then(function (r) { return r.json(); })
        .then(function (res) { handle(res, box); })
        .catch(function () { box.innerHTML = '<div class="banner banner-error">网络错误，请重试</div>'; })
        .finally(function () { if (btn) btn.disabled = false; });
    },

    /* 通用对话（智能助手页用） */
    chat: function (payload, box, btn) {
      box.innerHTML = '<div class="agent-loading">⏳ 助手正在思考并调用工具……</div>';
      if (btn) btn.disabled = true;
      return fetch('/api/agent/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      })
        .then(function (r) { return r.json(); })
        .then(function (res) { handle(res, box); })
        .catch(function () { box.innerHTML = '<div class="banner banner-error">网络错误，请重试</div>'; })
        .finally(function () { if (btn) btn.disabled = false; });
    }
  };
})();
