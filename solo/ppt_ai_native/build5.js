const pptxgen = require("pptxgenjs");

const pres = new pptxgen();
pres.layout = "LAYOUT_16x9";
pres.author = "内部学习分享";
pres.title = "AI Native 组织（5 页精简版）";

// ============================================================
// 尺寸与配色
// ============================================================
const SLIDE_W = 10;
const SLIDE_H = 5.625;
const M = 0.55;
const CW = SLIDE_W - M * 2;

const C = {
  ink: "14161A",
  ink2: "232A33",
  ember: "D9542B",
  emberDeep: "A83C1C",
  gold: "C99A3F",
  cream: "F7F3EC",
  white: "FFFFFF",
  text: "1F2328",
  muted: "7A7168",
  faint: "A79C8E",
  line: "E3DACD",
};

const F_TITLE = "Noto Serif SC";
const F_BODY = "Microsoft YaHei";

// ============================================================
// 容器系统（子元素坐标相对卡片）
// ============================================================
function createVirtualNode(type, data, parentX = 0, parentY = 0) {
  const opts = data.opts || {};
  const node = {
    type,
    data,
    absX: parentX + (opts.x || 0),
    absY: parentY + (opts.y || 0),
    w: opts.w || 0,
    h: opts.h || 0,
    children: [],
  };
  node.addShape = function (shapeType, o = {}) {
    const child = createVirtualNode("shape", { shapeType, opts: o }, node.absX, node.absY);
    node.children.push(child);
    return child;
  };
  node.addText = function (text, o = {}) {
    const safe = { fit: "shrink", ...o };
    const child = createVirtualNode("text", { text, opts: safe }, node.absX, node.absY);
    node.children.push(child);
    return child;
  };
  return node;
}

function flattenNode(node, realSlide) {
  const absOpts = { ...node.data.opts, x: node.absX, y: node.absY };
  if (node.type === "shape") realSlide.addShape(node.data.shapeType, absOpts);
  else if (node.type === "text") realSlide.addText(node.data.text, absOpts);
  node.children.forEach((child) => flattenNode(child, realSlide));
}

const originalAddSlide = pres.addSlide.bind(pres);
pres.addSlide = function (options) {
  const realSlide = originalAddSlide(options);
  const virtualSlide = {
    children: [],
    _realSlide: realSlide,
    set background(val) {
      realSlide.background = val;
    },
    get background() {
      return realSlide.background;
    },
    addShape: function (shapeType, opts = {}) {
      const node = createVirtualNode("shape", { shapeType, opts }, 0, 0);
      this.children.push(node);
      return node;
    },
    addText: function (text, opts = {}) {
      const node = createVirtualNode("text", { text, opts: { fit: "shrink", ...opts } }, 0, 0);
      this.children.push(node);
      return node;
    },
    render: function () {
      this.children.forEach((child) => flattenNode(child, realSlide));
    },
  };
  return virtualSlide;
};

// ============================================================
// 通用组件
// ============================================================
function card(slide, { x, y, w, h, fill = C.white, line = C.line, radius = 0.07 }) {
  return slide.addShape(pres.shapes.ROUNDED_RECTANGLE, {
    x, y, w, h,
    rectRadius: radius,
    fill: { color: fill },
    line: { color: line, width: 0.75 },
    shadow: { type: "outer", color: "000000", blur: 7, offset: 2, angle: 90, opacity: 0.07 },
  });
}

let pageNum = 0;
function header(slide, title, kicker, titleSize = 26) {
  slide.addShape(pres.shapes.RECTANGLE, {
    x: M, y: 0.45, w: 0.13, h: 0.13,
    fill: { color: C.ember }, line: { width: 0 },
  });
  slide.addText(kicker, {
    x: M + 0.24, y: 0.37, w: 6.5, h: 0.28,
    fontFace: F_BODY, fontSize: 10.5, bold: true, color: C.ember, charSpacing: 1.2, margin: 0, fit: "none",
  });
  slide.addText(title, {
    x: M, y: 0.64, w: CW, h: 0.62,
    fontFace: F_TITLE, fontSize: titleSize, bold: true, color: C.ink,
    charSpacing: 0.8, margin: 0, valign: "top", fit: "none",
  });
}

function footer(slide) {
  slide.addText("内部学习分享 · AI Native 组织", {
    x: M, y: 5.26, w: 6, h: 0.2,
    fontFace: F_BODY, fontSize: 8, color: C.faint, margin: 0, fit: "none",
  });
  slide.addText(String(pageNum).padStart(2, "0"), {
    x: SLIDE_W - M - 0.5, y: 5.22, w: 0.5, h: 0.24,
    fontFace: F_BODY, fontSize: 9, bold: true, color: C.ember, align: "right", margin: 0, fit: "none",
  });
}

function contentPage(title, kicker, titleSize) {
  const s = pres.addSlide();
  s.background = { color: C.cream };
  header(s, title, kicker, titleSize);
  pageNum += 1;
  footer(s);
  return s;
}

// ============================================================
// 01 封面
// ============================================================
{
  const s = pres.addSlide();
  s.background = { color: C.ink };
  s.addShape(pres.shapes.OVAL, {
    x: 6.35, y: 0.9, w: 3.4, h: 3.4,
    fill: { color: C.ember, transparency: 88 }, line: { width: 0 },
  });
  s.addShape(pres.shapes.OVAL, {
    x: 7.0, y: 1.66, w: 2.1, h: 2.1,
    fill: { color: C.ink, transparency: 100 }, line: { color: C.ember, width: 0.9, transparency: 60 },
  });
  s.addText("小鹅通 AI 转型的实践分享", {
    x: 0.78, y: 1.06, w: 4.6, h: 0.28,
    fontFace: F_BODY, fontSize: 11, bold: true, color: C.ember, charSpacing: 1.6, margin: 0, fit: "none",
  });
  s.addShape(pres.shapes.RECTANGLE, {
    x: 0.75, y: 1.44, w: 0.95, h: 0.07,
    fill: { color: C.ember }, line: { width: 0 },
  });
  s.addText("AI Native 组织", {
    x: 0.75, y: 1.66, w: 8.4, h: 0.9,
    fontFace: F_TITLE, fontSize: 44, bold: true, color: C.cream, charSpacing: 2, margin: 0, fit: "none",
  });
  s.addText("超级个体、火锅型组织，\n与一场还在进行中的转型", {
    x: 0.78, y: 2.6, w: 7.2, h: 0.95,
    fontFace: F_TITLE, fontSize: 18, color: "C9BFB2", lineSpacingMultiple: 1.25, margin: 0, fit: "none",
  });

  const chips = ["超级个体", "火锅型组织", "上下文", "手搓应用", "卖结果"];
  chips.forEach((t, i) => {
    const x = 0.75 + i * 1.82;
    s.addText(t, {
      x, y: 3.96, w: 1.62, h: 0.46,
      fontFace: F_BODY, fontSize: 10.5, bold: true, color: "E2D8CA",
      fill: { color: "1F2328" }, line: { color: "5A5048", width: 0.75 },
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });

  s.addText("内部学习分享  ·  2026.12", {
    x: 0.78, y: 4.72, w: 5.5, h: 0.28,
    fontFace: F_BODY, fontSize: 11, color: C.faint, charSpacing: 1, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "今天只讲五件事：组织怎么变、上下文怎么建、应用怎么长出来、一线怎么用、钱从哪里来。\n核心判断先给出来：多数 AI 转型失败，不是 AI 没用，是组织没变。"
  );
  s.render();
}

// ============================================================
// 02 组织形态：金字塔 vs 火锅
// ============================================================
{
  const s = contentPage("组织形态：从金字塔到火锅", "01 · 组织形态", 27);
  s.addText("超级个体：自己汇报、不管人，-1 / -2 直接汇报，月会挑人，用结果说话。", {
    x: M, y: 1.30, w: CW, h: 0.24,
    fontFace: F_BODY, fontSize: 10.5, color: C.muted, margin: 0, fit: "none",
  });

  // ---------- 左：新 · 火锅型组织 ----------
  const L = card(s, { x: 0.5, y: 1.62, w: 4.15, h: 3.24 });
  L.addText("新 · 火锅型组织", {
    x: 0.26, y: 0.16, w: 3.6, h: 0.3,
    fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  L.addText("AI 大脑居中 · 岗位环绕外圈", {
    x: 0.26, y: 0.44, w: 3.6, h: 0.22,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  const CX = 2.575;
  const CY = 3.45;
  const RO = 0.92;

  const roles = [
    ["销售", 90], ["财务", 45], ["运营", 0], ["客服", 315],
    ["研发", 270], ["交付", 225], ["HR", 180], ["采购", 135],
  ];
  roles.forEach(([label, deg]) => {
    const rad = (deg * Math.PI) / 180;
    const nx = CX + RO * Math.cos(rad);
    const ny = CY - RO * Math.sin(rad);
    s.addText(label, {
      x: nx - 0.36, y: ny - 0.12, w: 0.72, h: 0.24,
      fontFace: F_BODY, fontSize: 8, bold: true, color: C.text,
      fill: { color: C.white }, line: { color: C.line, width: 0.75 },
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });

  const core = s.addShape(pres.shapes.OVAL, {
    x: CX - 0.5, y: CY - 0.5, w: 1.0, h: 1.0,
    fill: { color: C.ember }, line: { color: C.emberDeep, width: 1 },
  });
  core.addText("AI 大脑", {
    x: 0.04, y: 0.24, w: 0.92, h: 0.28,
    fontFace: F_BODY, fontSize: 10.5, bold: true, color: C.white,
    align: "center", valign: "middle", margin: 0, fit: "none",
  });
  core.addText("专家 + AI + 程序", {
    x: 0, y: 0.53, w: 1.0, h: 0.2,
    fontFace: F_BODY, fontSize: 7, color: "F6D9CB",
    align: "center", valign: "middle", margin: 0, fit: "none",
  });

  L.addText("每个岗位直连同一个大脑，不经中间层。", {
    x: 0.26, y: 2.95, w: 3.6, h: 0.24,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  // ---------- 中：VS ----------
  const vs = s.addShape(pres.shapes.OVAL, {
    x: 4.75, y: 3.0, w: 0.5, h: 0.5,
    fill: { color: C.cream }, line: { color: C.ember, width: 1 },
  });
  vs.addText("VS", {
    x: 0, y: 0, w: 0.5, h: 0.5,
    fontFace: F_BODY, fontSize: 9.5, bold: true, color: C.ember,
    align: "center", valign: "middle", margin: 0, fit: "none",
  });

  // ---------- 右：旧 · 层级组织 ----------
  const R = card(s, { x: 5.35, y: 1.62, w: 4.1, h: 3.24 });
  R.addText("旧 · 层级组织", {
    x: 0.24, y: 0.16, w: 3.6, h: 0.3,
    fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  R.addText("层层汇报 · 信息层层失真", {
    x: 0.24, y: 0.44, w: 3.6, h: 0.22,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  const BAR_CX = 7.4;
  const bar = (w, y, fill, text) => {
    const b = s.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x: BAR_CX - w / 2, y, w, h: 0.28,
      rectRadius: 0.04, fill: { color: fill }, line: { width: 0 },
    });
    b.addText(text, {
      x: 0, y: 0, w, h: 0.28,
      fontFace: F_BODY, fontSize: 9, bold: true, color: C.cream,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  };
  bar(1.3, 2.44, C.ink, "老板 · 决策");
  bar(1.8, 2.84, C.ink2, "2 高管");
  bar(2.3, 3.24, "333B45", "3 经理");
  bar(2.8, 3.64, "414A54", "4 组长");
  bar(3.3, 4.04, "4F5862", "7 一线 · 大量岗位");

  [2.735, 3.135, 3.535, 3.935].forEach((y) => {
    s.addShape(pres.shapes.DOWN_ARROW, {
      x: BAR_CX - 0.055, y, w: 0.11, h: 0.09,
      fill: { color: C.ember }, line: { width: 0 },
    });
  });

  R.addText("信息层报、指令层达；层越多，越慢、越失真。", {
    x: 0.24, y: 2.9, w: 3.6, h: 0.24,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  s._realSlide.addNotes(
    "先给判断：多数 AI 转型失败，不是 AI 没用，是组织没变。\n超级个体：不再管人，自己汇报，-1 / -2 直接汇报，月会挑人看结果。\n左边火锅型组织：AI 大脑在圆心，八个岗位环绕外圈，每个岗位直连同一个大脑，AI 不会被困在局部。\n右边层级组织：老板、2 高管、3 经理、4 组长、7 一线，信息层层上报、指令层层下达，中间层越多越慢越失真。\n一句话：层级靠传递，火锅靠共享。"
  );
  s.render();
}

// ============================================================
// 03 上下文：所有汇报进系统
// ============================================================
{
  const s = contentPage("上下文：所有汇报，必须进系统", "02 · 上下文", 26);

  const steps = [
    ["汇报", "每个人对上汇报\n不再只发微信"],
    ["结构化", "变成事实、数据\n口径统一"],
    ["AI 大脑", "形成全局理解\n可追溯、可复用"],
    ["决策执行", "更快更准\n少开无效会"],
  ];
  const bw = 2.03;
  steps.forEach((st, i) => {
    const x = M + i * (bw + 0.26);
    const bx = card(s, {
      x, y: 1.66, w: bw, h: 0.88,
      fill: i === 2 ? C.ink : C.white,
      line: i === 2 ? C.ink : C.line,
    });
    bx.addText(st[0], {
      x: 0, y: 0.06, w: bw, h: 0.38,
      fontFace: F_BODY, fontSize: 14, bold: true, color: i === 2 ? C.cream : C.text,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
    bx.addText(String(i + 1).padStart(2, "0"), {
      x: 0, y: 0.52, w: bw, h: 0.24,
      fontFace: F_BODY, fontSize: 9, color: i === 2 ? C.gold : C.faint, align: "center", margin: 0, fit: "none",
    });
    s.addText(st[1], {
      x, y: 2.62, w: bw, h: 0.5,
      fontFace: F_BODY, fontSize: 9.5, color: C.muted, align: "center", lineSpacingMultiple: 1.2, margin: 0, fit: "none",
    });
    if (i < steps.length - 1) {
      s.addShape(pres.shapes.RIGHT_ARROW, {
        x: x + bw + 0.045, y: 2.0, w: 0.17, h: 0.2,
        fill: { color: C.ember }, line: { width: 0 },
      });
    }
  });

  const lc = card(s, { x: M, y: 3.28, w: 4.35, h: 1.4 });
  lc.addText("专家与技能：用范围换准确", {
    x: 0.28, y: 0.16, w: 3.8, h: 0.28,
    fontFace: F_BODY, fontSize: 12.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  [
    "差旅分析、法务合同：把专业判断固化下来",
    "限制不是能力不足，是让输出稳定可控",
    "发动员工自己做专家，谁懂谁教给 AI",
  ].forEach((t, i) => {
    lc.addText("· " + t, {
      x: 0.28, y: 0.52 + i * 0.28, w: 3.8, h: 0.26,
      fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
    });
  });

  const rc = card(s, { x: 5.0, y: 3.28, w: 4.45, h: 1.4 });
  rc.addText("吵架，多半是上下文不对齐", {
    x: 0.28, y: 0.16, w: 3.9, h: 0.28,
    fontFace: F_BODY, fontSize: 12.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  [
    "版本不同、口径不同、时间点不同",
    "AI 先把事实拉平，再讨论判断",
    "顺序：事实 → 判断 → 立场",
  ].forEach((t, i) => {
    rc.addText("· " + t, {
      x: 0.28, y: 0.52 + i * 0.28, w: 3.9, h: 0.26,
      fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
    });
  });

  s._realSlide.addNotes(
    "信息只有一个来源：所有汇报必须进系统。\n口头说的、微信里的、Excel 里的，都要变成结构化的事实，AI 才能理解、组织才能复用。谁不进来，谁就不在系统里。\n第二层是专家与技能：把专业判断固化下来，划定范围反而更准；而且要发动员工自己做专家。\n很多争吵不是立场问题，是大家拿着不同版本的「事实」；AI 先把事实拉平，顺序是事实、判断、立场。"
  );
  s.render();
}

// ============================================================
// 04 应用与一线
// ============================================================
{
  const s = contentPage("应用：员工手搓，千人千面", "03 · 应用与一线", 26);

  const stats = [
    ["人人会用", "不需要培训手册"],
    ["人人会建", "不需要懂代码"],
    ["0 等待", "不用排 IT 的期"],
  ];
  const sw = 2.83;
  stats.forEach((st, i) => {
    const x = M + i * (sw + 0.2);
    const cd = card(s, { x, y: 1.6, w: sw, h: 0.9 });
    cd.addText(st[0], {
      x: 0.26, y: 0.1, w: sw - 0.5, h: 0.42,
      fontFace: F_TITLE, fontSize: 21, bold: true, color: C.ember, margin: 0, valign: "middle", fit: "none",
    });
    cd.addText(st[1], {
      x: 0.26, y: 0.54, w: sw - 0.5, h: 0.26,
      fontFace: F_BODY, fontSize: 10, color: C.muted, margin: 0, fit: "none",
    });
  });

  const mods = ["销售", "财务", "运营", "客服", "HR", "研发"];
  const mw = 1.383;
  mods.forEach((m, i) => {
    const x = M + i * (mw + 0.12);
    const cd = card(s, { x, y: 2.62, w: mw, h: 0.6, radius: 0.05 });
    cd.addShape(pres.shapes.RECTANGLE, {
      x: 0, y: 0, w: mw, h: 0.05,
      fill: { color: i % 2 === 0 ? C.ember : C.gold }, line: { width: 0 },
    });
    cd.addText(m, {
      x: 0, y: 0.14, w: mw, h: 0.42,
      fontFace: F_BODY, fontSize: 11, bold: true, color: C.text,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });

  const fc = card(s, { x: M, y: 3.34, w: 4.35, h: 1.3 });
  fc.addText("财务：4 会计 + 1 财务 + 1 AI", {
    x: 0.28, y: 0.14, w: 3.8, h: 0.28,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.text, margin: 0, fit: "none",
  });
  fc.addText("年初 20 人，14 人转 BP / FDE；\n「要不你来」——财务开始对经营结果负责。", {
    x: 0.28, y: 0.5, w: 3.8, h: 0.62,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, lineSpacingMultiple: 1.3, margin: 0, fit: "none",
  });

  const oc = card(s, { x: 5.0, y: 3.34, w: 4.45, h: 1.3, fill: C.ink, line: C.ink });
  oc.addText("运营：几万客户装进 AI", {
    x: 0.28, y: 0.14, w: 3.9, h: 0.28,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.cream, margin: 0, fit: "none",
  });
  oc.addText("项目、工单、Agent 串成一条线；\n客户信息量大到岗位装不下，AI 可以。", {
    x: 0.28, y: 0.5, w: 3.9, h: 0.62,
    fontFace: F_BODY, fontSize: 9.5, color: "C0B5A7", lineSpacingMultiple: 1.3, margin: 0, fit: "none",
  });

  s.addText("公司只剩两种人：做决策的人，和 AI 无法替代的人。", {
    x: M, y: 4.74, w: CW, h: 0.3,
    fontFace: F_TITLE, fontSize: 13, bold: true, color: C.emberDeep, margin: 0, fit: "none",
  });

  s._realSlide.addNotes(
    "CRM 是员工自己手搓出来的，不是采购的。意义不在 CRM，而在证明业务人员可以自己造工具：会用表格就会建应用，不用排 IT 的期。\n一个应用千人千面，每个岗位有自己的工作台。\n财务：年初 20 人，现在 4 会计 + 1 财务 + 1 AI，14 人转 BP / FDE，从核算走向经营。\n运营：几万客户的项目、工单、Agent 串成一条线，AI 直接对接客户。\n最后结论：公司只剩两种人——做决策的人，和 AI 无法替代的人。"
  );
  s.render();
}

// ============================================================
// 05 工作台实拍
// ============================================================
{
  const s = contentPage("工作台：一个入口，千人千面", "03 · 应用与一线", 26);

  card(s, { x: 0.48, y: 1.5, w: 6.14, h: 3.23, fill: C.white, radius: 0.05 });

  s.addText([
    { text: "完全仿照 WorkBuddy 界面", options: { bold: true, color: C.ember } },
    { text: "  ·  基于 DeepSeek harness 搭建", options: { color: C.muted } },
  ], {
    x: 0.55, y: 4.82, w: 6.0, h: 0.24,
    fontFace: F_BODY, fontSize: 9.5, margin: 0, fit: "none",
  });

  const notes = [
    ["01", "一个入口", "对话就是工作台，不用在系统之间跳。"],
    ["02", "自己的应用", "员工按岗位生成，不用排 IT 的期。"],
    ["03", "AI 同事", "任务在跑、进度可见，不是黑盒。"],
    ["04", "专家与数据", "已上线专家、统一口径的数据都在里面。"],
  ];
  const nx = 6.75;
  notes.forEach((n, i) => {
    const y = 1.62 + i * 0.78;
    s.addText(n[0], {
      x: nx, y: y - 0.02, w: 0.34, h: 0.3,
      fontFace: F_TITLE, fontSize: 13, bold: true, color: C.ember, margin: 0, fit: "none",
    });
    s.addText(n[1], {
      x: nx + 0.4, y: y - 0.04, w: 2.35, h: 0.26,
      fontFace: F_BODY, fontSize: 11.5, bold: true, color: C.text, margin: 0, fit: "none",
    });
    s.addText(n[2], {
      x: nx + 0.4, y: y + 0.22, w: 2.35, h: 0.44,
      fontFace: F_BODY, fontSize: 8.8, color: C.muted, lineSpacingMultiple: 1.2, margin: 0, fit: "none",
    });
  });

  s._realSlide.addNotes(
    "这一页直接给他们看界面：界面完全仿照 WorkBuddy，底层是 DeepSeek harness。\n四个看点：一是一个入口，对话就是工作台，不用在系统之间跳；二是我的应用，员工按岗位自己生成，不排 IT 的期；三是右边的 AI 同事，任务在跑、进度可见；四是专家和数据都在里面，口径统一。\n统一的是入口和体验，个性化的是每个岗位的内容——这就是一个应用千人千面。"
  );
  s.render();
  s._realSlide.addImage({
    path: "D:/mystock/solo/ppt_ai_native/assets/wb_ui_final.png",
    x: 0.55, y: 1.57, w: 6.0, h: 3.112,
  });
}

// ============================================================
// 05 落地与第二曲线
// ============================================================
{
  const s = contentPage("落地：先活下来，再谈第二曲线", "04 · 落地", 26);

  const steps = [
    ["降本", C.ink2, C.cream],
    ["转型", C.ink2, C.cream],
    ["AI Native", C.ember, C.white],
    ["增效", C.gold, C.ink],
  ];
  steps.forEach((st, i) => {
    const x = M + i * 2.08;
    const sh = s.addShape(pres.shapes.CHEVRON, {
      x, y: 1.6, w: 2.07, h: 0.8,
      fill: { color: st[1] }, line: { color: st[1], width: 0 },
    });
    sh.addText(st[0], {
      x: 0.12, y: 0, w: 1.75, h: 0.8,
      fontFace: F_BODY, fontSize: 13.5, bold: true, color: st[2],
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });

  const c1 = card(s, { x: M, y: 2.52, w: 4.35, h: 0.84 });
  c1.addText("结果", {
    x: 0.28, y: 0.1, w: 1.2, h: 0.24,
    fontFace: F_BODY, fontSize: 9.5, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  c1.addText("业绩降了，费用降了，利润改善了。", {
    x: 0.28, y: 0.4, w: 3.8, h: 0.34,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.text, margin: 0, fit: "none",
  });

  const c2 = card(s, { x: 5.0, y: 2.52, w: 4.45, h: 0.84 });
  c2.addText("认知", {
    x: 0.28, y: 0.1, w: 1.2, h: 0.24,
    fontFace: F_BODY, fontSize: 9.5, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  c2.addText("本体（Ontology）是一家企业的语言。", {
    x: 0.28, y: 0.4, w: 3.9, h: 0.34,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.text, margin: 0, fit: "none",
  });

  const bc = card(s, { x: M, y: 3.48, w: 4.35, h: 1.04 });
  bc.addText("第二曲线：面向企业 FDE 做「大脑」的生意", {
    x: 0.28, y: 0.12, w: 3.8, h: 0.28,
    fontFace: F_BODY, fontSize: 11, bold: true, color: C.text, margin: 0, fit: "none",
  });
  bc.addText("利益大 · 交付重 · 市场极大 · 效果明显", {
    x: 0.28, y: 0.46, w: 3.8, h: 0.26,
    fontFace: F_BODY, fontSize: 10, bold: true, color: C.ember, margin: 0, fit: "none",
  });
  bc.addText("值得战略投入。", {
    x: 0.28, y: 0.72, w: 3.8, h: 0.24,
    fontFace: F_BODY, fontSize: 9, color: C.muted, margin: 0, fit: "none",
  });

  const dc = card(s, { x: 5.0, y: 3.48, w: 4.45, h: 1.04, fill: C.ink, line: C.ink });
  dc.addText("卖结果，不卖工具", {
    x: 0.28, y: 0.12, w: 3.9, h: 0.28,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.cream, margin: 0, fit: "none",
  });
  dc.addText("品牌是护城河，系统只是门槛；\n人的价值变大了，未来是合伙人制。", {
    x: 0.28, y: 0.46, w: 3.9, h: 0.5,
    fontFace: F_BODY, fontSize: 9, color: "C0B5A7", lineSpacingMultiple: 1.25, margin: 0, fit: "none",
  });

  s.addText("战略就是听老板的，没共识也要推。", {
    x: M, y: 4.66, w: CW, h: 0.34,
    fontFace: F_TITLE, fontSize: 13, bold: true, color: C.emberDeep, margin: 0, fit: "none",
  });

  s._realSlide.addNotes(
    "顺序不能反：先降本，再转型，做到 AI Native，最后才是增效。\n先把成本降下来、利润改善，公司活下来，才有资格谈「神功」。\n本体（Ontology）是企业的语言，把业务概念、规则、数据关系定义清楚，AI 才真正懂这家公司。\n第二曲线：面向企业 FDE 做企业大脑的生意，利益大、交付重、市场极大、效果明显。\n商业模式从卖工具变成卖结果；品牌是护城河，系统只是门槛。\n最后一句：战略就是听老板的，没共识也要推。"
  );
  s.render();
}

// ============================================================
// 输出
// ============================================================
pres.writeFile({ fileName: "AI_Native组织_分享版.pptx" }).then((f) => {
  console.log("OK: " + f);
});
