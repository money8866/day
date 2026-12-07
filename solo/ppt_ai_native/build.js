const pptxgen = require("pptxgenjs");

const pres = new pptxgen();
pres.layout = "LAYOUT_16x9";
pres.author = "内部学习分享";
pres.title = "AI Native 组织：超级个体与火锅型组织";
pres.subject = "企业 AI 转型实践笔记";

// ============================================================
// 尺寸与配色
// ============================================================
const SLIDE_W = 10;
const SLIDE_H = 5.625;
const M = 0.55;
const CW = SLIDE_W - M * 2;
const TOP = 1.72;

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
// 容器系统（含文字自适应）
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
  node.addImage = function (o = {}) {
    const child = createVirtualNode("image", { opts: o }, node.absX, node.absY);
    node.children.push(child);
    return child;
  };
  return node;
}

function flattenNode(node, realSlide) {
  const absOpts = { ...node.data.opts, x: node.absX, y: node.absY };
  if (node.type === "shape") realSlide.addShape(node.data.shapeType, absOpts);
  else if (node.type === "text") realSlide.addText(node.data.text, absOpts);
  else if (node.type === "image") realSlide.addImage(absOpts);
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
    addImage: function (opts = {}) {
      const node = createVirtualNode("image", { opts }, 0, 0);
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

function footer(slide, num, label) {
  slide.addText(label, {
    x: M, y: 5.24, w: 6, h: 0.22,
    fontFace: F_BODY, fontSize: 8.5, color: C.faint, margin: 0, fit: "none",
  });
  slide.addText(String(num).padStart(2, "0"), {
    x: SLIDE_W - M - 0.5, y: 5.2, w: 0.5, h: 0.26,
    fontFace: F_BODY, fontSize: 9.5, bold: true, color: C.ember, align: "right", margin: 0, fit: "none",
  });
}

let pageNum = 0;
function contentPage(title, kicker, opts = {}) {
  const s = pres.addSlide();
  s.background = { color: C.cream };
  s.addShape(pres.shapes.RECTANGLE, {
    x: M, y: 0.45, w: 0.13, h: 0.13,
    fill: { color: C.ember }, line: { width: 0 },
  });
  s.addText(kicker, {
    x: M + 0.24, y: 0.37, w: 6.5, h: 0.28,
    fontFace: F_BODY, fontSize: 10.5, bold: true, color: C.ember, charSpacing: 1.2, margin: 0, fit: "none",
  });
  s.addText(title, {
    x: M, y: 0.66, w: CW, h: 0.8,
    fontFace: F_TITLE, fontSize: opts.titleSize || 29, bold: true, color: C.ink,
    charSpacing: 0.8, margin: 0, valign: "top", fit: "none",
  });
  pageNum += 1;
  footer(s, pageNum, opts.label || "内部学习分享 · AI Native 组织");
  return s;
}

function rows(slide, items, { x, y, w, gap = 0.95, leadSize = 15.5, descSize = 12.5 }) {
  items.forEach((it, i) => {
    const yy = y + i * gap;
    slide.addShape(pres.shapes.OVAL, {
      x, y: yy + 0.06, w: 0.3, h: 0.3,
      fill: { color: C.ember }, line: { color: C.ember, width: 0 },
    });
    slide.addText(String(i + 1), {
      x, y: yy + 0.06, w: 0.3, h: 0.3,
      fontFace: F_BODY, fontSize: 9.5, bold: true, color: C.white,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
    slide.addText(it[0], {
      x: x + 0.44, y: yy, w: w - 0.44, h: 0.34,
      fontFace: F_BODY, fontSize: leadSize, bold: true, color: C.text, margin: 0, valign: "middle", fit: "none",
    });
    slide.addText(it[1], {
      x: x + 0.44, y: yy + 0.36, w: w - 0.44, h: 0.52,
      fontFace: F_BODY, fontSize: descSize, color: C.muted, margin: 0, valign: "top", fit: "none",
    });
  });
}

function bullets(slide, items, { x, y, w, gap = 0.68, size = 13.5 }) {
  items.forEach((t, i) => {
    const yy = y + i * gap;
    slide.addShape(pres.shapes.RECTANGLE, {
      x, y: yy + 0.16, w: 0.1, h: 0.1,
      fill: { color: C.ember }, line: { width: 0 },
    });
    slide.addText(t, {
      x: x + 0.26, y: yy, w: w - 0.26, h: 0.54,
      fontFace: F_BODY, fontSize: size, color: C.text, margin: 0, valign: "top", fit: "none",
    });
  });
}

function divider(num, title, sub) {
  const s = pres.addSlide();
  s.background = { color: C.ink };
  s.addText(num, {
    x: 0.3, y: 0.05, w: 3.2, h: 1.9,
    fontFace: F_TITLE, fontSize: 110, bold: true, color: "2B211C", margin: 0, fit: "none",
  });
  s.addShape(pres.shapes.OVAL, {
    x: 6.95, y: 1.55, w: 3.0, h: 3.0,
    fill: { color: C.ember, transparency: 88 }, line: { width: 0 },
  });
  s.addShape(pres.shapes.RECTANGLE, {
    x: M, y: 2.3, w: 0.85, h: 0.055,
    fill: { color: C.ember }, line: { width: 0 },
  });
  s.addText(title, {
    x: M, y: 2.5, w: 8.6, h: 0.9,
    fontFace: F_TITLE, fontSize: 40, bold: true, color: C.cream, charSpacing: 1.5, margin: 0, fit: "none",
  });
  s.addText(sub, {
    x: M + 0.02, y: 3.42, w: 8.2, h: 0.5,
    fontFace: F_BODY, fontSize: 15, color: "B7ADA1", margin: 0, fit: "none",
  });
  pageNum += 1;
  footer(s, pageNum, "内部学习分享 · AI Native 组织");
  return s;
}

// ============================================================
// 01 封面
// ============================================================
{
  const s = pres.addSlide();
  s.background = { color: C.ink };
  s.addShape(pres.shapes.OVAL, {
    x: 5.9, y: 0.6, w: 4.0, h: 4.0,
    fill: { color: C.ember, transparency: 87 }, line: { width: 0 },
  });
  s.addShape(pres.shapes.OVAL, {
    x: 6.6, y: 1.5, w: 2.6, h: 2.6,
    fill: { color: C.ink, transparency: 100 }, line: { color: C.ember, width: 0.9, transparency: 55 },
  });
  s.addShape(pres.shapes.RECTANGLE, {
    x: 0.75, y: 1.55, w: 0.95, h: 0.07,
    fill: { color: C.ember }, line: { width: 0 },
  });
  s.addText("AI Native 组织", {
    x: 0.75, y: 1.8, w: 8.4, h: 0.95,
    fontFace: F_TITLE, fontSize: 46, bold: true, color: C.cream, charSpacing: 2, margin: 0, fit: "none",
  });
  s.addText("超级个体、火锅型组织，\n与一场还在进行中的转型", {
    x: 0.78, y: 2.86, w: 7.2, h: 1.0,
    fontFace: F_TITLE, fontSize: 19, color: "C9BFB2", lineSpacingMultiple: 1.25, margin: 0, fit: "none",
  });
  s.addText("内部学习分享  ·  2026.12", {
    x: 0.78, y: 4.72, w: 5.5, h: 0.3,
    fontFace: F_BODY, fontSize: 11, color: C.faint, charSpacing: 1, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "开场：这不是一套理论，是一家公司在真实业务里跑出来的做法。\n希望大家听完能带走三件事：组织怎么变、上下文怎么建、第一刀从哪里切。"
  );
  s.render();
}

// ============================================================
// 02 目录
// ============================================================
{
  const s = contentPage("今天讲五件事", "目录 / CONTENTS", { titleSize: 32 });
  const items = [
    ["01", "组织形态", "超级个体、AI 大脑与火锅型组织"],
    ["02", "上下文", "所有汇报进系统，专家与技能"],
    ["03", "应用", "员工手搓应用，一个应用千人千面"],
    ["04", "一线实践", "财务与运营，把 AI 用成同事"],
    ["05", "落地与第二曲线", "从活下来，到卖结果"],
  ];
  items.forEach((it, i) => {
    const y = 1.72 + i * 0.68;
    s.addText(it[0], {
      x: M, y, w: 0.7, h: 0.5,
      fontFace: F_TITLE, fontSize: 20, bold: true, color: C.ember, margin: 0, valign: "middle", fit: "none",
    });
    s.addText(it[1], {
      x: 1.3, y, w: 2.5, h: 0.5,
      fontFace: F_BODY, fontSize: 16.5, bold: true, color: C.ink, margin: 0, valign: "middle", fit: "none",
    });
    s.addText(it[2], {
      x: 3.95, y, w: 5.4, h: 0.5,
      fontFace: F_BODY, fontSize: 13, color: C.muted, margin: 0, valign: "middle", fit: "none",
    });
  });
  s._realSlide.addNotes("五段式：先讲组织，再讲信息底座，然后是应用、一线案例，最后是落地路径和生意机会。");
  s.render();
}

// ============================================================
// 03 分隔：组织形态
// ============================================================
divider("01", "组织形态", "从「管人」到「AI 就是人」").render();

// ============================================================
// 04 超级个体
// ============================================================
{
  const s = contentPage("超级个体：一个人，一支队伍", "01 · 组织形态");
  rows(s, [
    ["自己汇报，不管人", "组织里不再有「管人」这件事，只对结果负责。"],
    ["-1、-2 直接汇报", "层级被压平，汇报对象整体上移，中间层被抽掉。"],
    ["月会挑人汇报", "不轮流、不排队，挑人——用结果说话。"],
  ], { x: M, y: 1.78, w: 5.35, gap: 1.02 });

  const c = card(s, { x: 6.2, y: 1.78, w: 3.25, h: 3.4 });
  c.addText("超级个体的配置", {
    x: 0.3, y: 0.24, w: 2.7, h: 0.3,
    fontFace: F_BODY, fontSize: 11, color: C.muted, charSpacing: 1, margin: 0, fit: "none",
  });
  c.addText("1 + N", {
    x: 0.3, y: 0.62, w: 2.7, h: 0.85,
    fontFace: F_TITLE, fontSize: 42, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  c.addText("1 个人，带一组 AI 同事", {
    x: 0.3, y: 1.5, w: 2.7, h: 0.35,
    fontFace: F_BODY, fontSize: 13.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  c.addText("一个人就是一个业务单元，\n汇报的是结果，不是人头。", {
    x: 0.3, y: 1.92, w: 2.7, h: 0.75,
    fontFace: F_BODY, fontSize: 11.5, color: C.muted, lineSpacingMultiple: 1.3, margin: 0, fit: "none",
  });
  c.addText("●  ●  ●  ●  ●  ●", {
    x: 0.3, y: 2.72, w: 2.7, h: 0.4,
    fontFace: F_BODY, fontSize: 14, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "关键词：不管理、只汇报。\n-1、-2 直接汇报，意味着中间层被压掉；月会不是排队汇报，而是挑人——被挑到的人讲结果。\n右边这张图想说明：一个人的产能边界，被一组 AI 同事重新定义了。"
  );
  s.render();
}

// ============================================================
// 05 AI 大脑 × 火锅型组织
// ============================================================
{
  const s = contentPage("AI 大脑 × 火锅型组织", "01 · 组织形态");

  const l = card(s, { x: M, y: TOP, w: 4.3, h: 2.55 });
  l.addText("AI 大脑", {
    x: 0.32, y: 0.24, w: 3.6, h: 0.32,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  l.addText("整体智能，基于 DeepSeek harness 构建。", {
    x: 0.32, y: 0.62, w: 3.66, h: 0.42,
    fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  l.addText("不是一堆工具，是一个能理解全局的大脑。", {
    x: 0.32, y: 1.08, w: 3.66, h: 0.3,
    fontFace: F_BODY, fontSize: 11.5, color: C.muted, margin: 0, fit: "none",
  });
  l.addText("1000", {
    x: 0.32, y: 1.48, w: 1.7, h: 0.66,
    fontFace: F_TITLE, fontSize: 34, bold: true, color: C.ember, margin: 0, fit: "none",
  });
  l.addText("个「清华毕业生」\n同时在线干活", {
    x: 2.05, y: 1.52, w: 1.9, h: 0.62,
    fontFace: F_BODY, fontSize: 11.5, color: C.muted, lineSpacingMultiple: 1.25, margin: 0, fit: "none",
  });

  const r = card(s, { x: 5.15, y: TOP, w: 4.3, h: 2.55 });
  r.addText("火锅型组织", {
    x: 0.32, y: 0.24, w: 3.6, h: 0.32,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  r.addText("一个锅底，所有人往里下菜", {
    x: 0.32, y: 0.62, w: 3.66, h: 0.38,
    fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  const rItems = [
    ["一个锅底", "同一套 AI 能力，全公司共用"],
    ["各自下菜", "各自带业务、带专家进来"],
    ["越煮越浓", "数据与经验持续沉淀进大脑"],
  ];
  rItems.forEach((it, i) => {
    const yy = 1.12 + i * 0.44;
    r.addShape(pres.shapes.OVAL, {
      x: 0.34, y: yy + 0.08, w: 0.16, h: 0.16,
      fill: { color: C.ember }, line: { width: 0 },
    });
    r.addText([
      { text: it[0] + "  ", options: { bold: true, color: C.text } },
      { text: it[1], options: { color: C.muted } },
    ], {
      x: 0.58, y: yy, w: 3.45, h: 0.32,
      fontFace: F_BODY, fontSize: 11.5, margin: 0, valign: "middle", fit: "none",
    });
  });

  const strip = card(s, { x: M, y: 4.42, w: CW, h: 0.64, fill: C.ink, line: C.ink });
  strip.addText("仿 WorkBuddy，全面一致的体验     ｜     经营、管理全透明", {
    x: 0.32, y: 0, w: CW - 0.6, h: 0.64,
    fontFace: F_BODY, fontSize: 13, bold: true, color: C.cream, charSpacing: 0.8,
    align: "center", valign: "middle", margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "AI 大脑是「整体智能」：不是每个人各用一个工具，而是全公司共享一个大脑，基于 DeepSeek harness 构建。\n火锅的比喻：锅底是共用的 AI 能力，下菜是各业务各专家，煮得越久汤越浓——数据沉淀。\n对员工的体感：来了 1000 个清华毕业生，随叫随到。"
  );
  s.render();
}

// ============================================================
// 05b 两种组织对比：火锅 vs 金字塔
// ============================================================
{
  const s = contentPage("多数 AI 转型失败：不是 AI 没用，是组织没变", "01 · 组织形态", { titleSize: 25 });

  // ---------- 左：新 · 火锅型组织 ----------
  const L = card(s, { x: 0.5, y: 1.56, w: 4.15, h: 3.52 });
  L.addText("新 · 火锅型组织", {
    x: 0.26, y: 0.16, w: 3.6, h: 0.3,
    fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  L.addText("AI 大脑居中 · 岗位环绕外圈", {
    x: 0.26, y: 0.44, w: 3.6, h: 0.24,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  const CX = 2.575;
  const CY = 3.5;
  const RO = 0.98;

  const roles = [
    ["销售", 90], ["财务", 45], ["运营", 0], ["客服", 315],
    ["研发", 270], ["交付", 225], ["HR", 180], ["采购", 135],
  ];
  roles.forEach(([label, deg]) => {
    const rad = (deg * Math.PI) / 180;
    const nx = CX + RO * Math.cos(rad);
    const ny = CY - RO * Math.sin(rad);
    s.addText(label, {
      x: nx - 0.37, y: ny - 0.13, w: 0.74, h: 0.26,
      fontFace: F_BODY, fontSize: 8.5, bold: true, color: C.text,
      fill: { color: C.white }, line: { color: C.line, width: 0.75 },
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });

  const core = s.addShape(pres.shapes.OVAL, {
    x: CX - 0.56, y: CY - 0.56, w: 1.12, h: 1.12,
    fill: { color: C.ember }, line: { color: C.emberDeep, width: 1 },
  });
  core.addText("AI 大脑", {
    x: 0.06, y: 0.28, w: 1.0, h: 0.3,
    fontFace: F_BODY, fontSize: 11, bold: true, color: C.white,
    align: "center", valign: "middle", margin: 0, fit: "none",
  });
  core.addText("专家 + AI + 程序", {
    x: 0.02, y: 0.58, w: 1.08, h: 0.22,
    fontFace: F_BODY, fontSize: 7.5, color: "F6D9CB",
    align: "center", valign: "middle", margin: 0, fit: "none",
  });

  L.addText("大脑直达每个岗位，AI 不被困在局部，也支撑老板决策。", {
    x: 0.26, y: 3.14, w: 3.6, h: 0.3,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  // ---------- 中：VS ----------
  const vs = s.addShape(pres.shapes.OVAL, {
    x: 4.75, y: 3.15, w: 0.5, h: 0.5,
    fill: { color: C.cream }, line: { color: C.ember, width: 1 },
  });
  vs.addText("VS", {
    x: 0, y: 0, w: 0.5, h: 0.5,
    fontFace: F_BODY, fontSize: 9.5, bold: true, color: C.ember,
    align: "center", valign: "middle", margin: 0, fit: "none",
  });

  // ---------- 右：旧 · 层级组织 ----------
  const R = card(s, { x: 5.35, y: 1.56, w: 4.1, h: 3.52 });
  R.addText("旧 · 层级组织", {
    x: 0.24, y: 0.16, w: 3.6, h: 0.3,
    fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  R.addText("层层汇报 · 信息层层失真", {
    x: 0.24, y: 0.44, w: 3.6, h: 0.24,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  const BAR_CX = 7.4;
  const bar = (w, y, fill, text) => {
    const b = s.addShape(pres.shapes.ROUNDED_RECTANGLE, {
      x: BAR_CX - w / 2, y, w, h: 0.32,
      rectRadius: 0.05, fill: { color: fill }, line: { width: 0 },
    });
    b.addText(text, {
      x: 0, y: 0, w, h: 0.32,
      fontFace: F_BODY, fontSize: 9.5, bold: true, color: C.cream,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  };
  bar(1.35, 2.34, C.ink, "老板 · 决策");
  bar(1.95, 2.82, C.ink2, "2 高管");
  bar(2.55, 3.30, "333B45", "3 经理");
  bar(3.12, 3.78, "414A54", "4 组长");
  bar(3.62, 4.26, "4F5862", "7 一线 · 大量岗位");

  [2.68, 3.16, 3.64, 4.12].forEach((y) => {
    s.addShape(pres.shapes.DOWN_ARROW, {
      x: BAR_CX - 0.06, y, w: 0.12, h: 0.13,
      fill: { color: C.ember }, line: { width: 0 },
    });
  });

  R.addText("信息层报、指令层达；中间层越多，越慢、越失真。", {
    x: 0.24, y: 3.14, w: 3.6, h: 0.3,
    fontFace: F_BODY, fontSize: 9.5, color: C.muted, margin: 0, fit: "none",
  });

  s._realSlide.addNotes(
    "先给判断：多数 AI 转型失败，不是 AI 没用，是组织没变。\n左边新组织：AI 大脑在圆心，销售、财务、运营、客服、研发、交付、HR、采购八个岗位环绕外圈，每个岗位直连同一个大脑，不经过中间层，AI 也不会被困在某个局部。\n右边旧组织：老板拍板，2 个高管、3 个经理、4 个组长、7 个一线，信息层层上报、指令层层下达，中间层越多，反应越慢、信息越失真。\n一句话总结：层级组织靠「传递」，火锅型组织靠「共享」。"
  );
  s.render();
}

// ============================================================
// 06 分隔：上下文
// ============================================================
divider("02", "上下文", "AI 的燃料，是真实、对齐、可追溯的信息").render();

// ============================================================
// 07 所有汇报进系统
// ============================================================
{
  const s = contentPage("所有汇报，必须进 AI 系统", "02 · 上下文");

  const steps = [
    ["汇报", "每个人对上汇报\n不再只发微信"],
    ["结构化", "变成事实、数据\n口径统一"],
    ["AI 大脑", "形成全局理解\n可追溯、可复用"],
    ["决策与执行", "更快、更准\n少开无效会"],
  ];
  const bw = 2.03;
  const gap = 0.24;
  steps.forEach((st, i) => {
    const x = M + i * (bw + gap);
    const bx = card(s, { x, y: 2.0, w: bw, h: 1.02, fill: i === 2 ? C.ink : C.white, line: i === 2 ? C.ink : C.line });
    bx.addText(st[0], {
      x: 0, y: 0.08, w: bw, h: 0.42,
      fontFace: F_BODY, fontSize: 15, bold: true, color: i === 2 ? C.cream : C.text,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
    bx.addText(String(i + 1).padStart(2, "0"), {
      x: 0, y: 0.6, w: bw, h: 0.3,
      fontFace: F_BODY, fontSize: 9.5, color: i === 2 ? C.gold : C.faint, align: "center", margin: 0, fit: "none",
    });
    s.addText(st[1], {
      x, y: 3.12, w: bw, h: 0.62,
      fontFace: F_BODY, fontSize: 11, color: C.muted, align: "center", lineSpacingMultiple: 1.25, margin: 0, fit: "none",
    });
    if (i < steps.length - 1) {
      s.addShape(pres.shapes.RIGHT_ARROW, {
        x: x + bw + 0.035, y: 2.4, w: 0.17, h: 0.22,
        fill: { color: C.ember }, line: { width: 0 },
      });
    }
  });

  const note = card(s, { x: M, y: 4.05, w: CW, h: 0.86, fill: "F1E7D9", line: "E7D8C4" });
  note.addText("信息只有一个来源：从汇报进系统。", {
    x: 0.34, y: 0.08, w: CW - 0.68, h: 0.34,
    fontFace: F_BODY, fontSize: 15, bold: true, color: C.ink, margin: 0, fit: "none",
  });
  note.addText("谁不进来，谁就不在系统里——也就无法被 AI 理解、被组织复用。", {
    x: 0.34, y: 0.44, w: CW - 0.68, h: 0.32,
    fontFace: F_BODY, fontSize: 12, color: C.muted, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "很多人问信息怎么来的。答案很土：所有汇报必须进系统。\n不是额外加负担，而是把原本口头的、微信里的、Excel 里的东西，变成结构化的事实。\n这是 AI 能不能动起来的前提。"
  );
  s.render();
}

// ============================================================
// 08 专家与技能
// ============================================================
{
  const s = contentPage("专家与技能：用范围换准确", "02 · 上下文");

  const specs = [
    ["差旅分析专家", "报销、行程、成本异常"],
    ["法务专家", "合同、条款、风险提示"],
  ];
  specs.forEach((sp, i) => {
    const x = M + i * 2.75;
    const cd = card(s, { x, y: TOP, w: 2.55, h: 1.12 });
    cd.addText(sp[0], {
      x: 0.24, y: 0.18, w: 2.1, h: 0.34,
      fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
    });
    cd.addText(sp[1], {
      x: 0.24, y: 0.58, w: 2.1, h: 0.34,
      fontFace: F_BODY, fontSize: 10.5, color: C.muted, margin: 0, fit: "none",
    });
  });

  const pts = [
    ["把专业判断固化成「专家」", "沉淀为可复用、可迭代的技能。"],
    ["发动员工自己做专家", "谁干得明白，谁就把它教给 AI。"],
    ["留下的人与影像", "一起沉淀为组织记忆，不随人流失。"],
  ];
  pts.forEach((p, i) => {
    const yy = 3.08 + i * 0.66;
    s.addShape(pres.shapes.RECTANGLE, {
      x: M, y: yy + 0.13, w: 0.1, h: 0.1,
      fill: { color: C.ember }, line: { width: 0 },
    });
    s.addText([
      { text: p[0] + "　", options: { bold: true, color: C.text, fontSize: 12.5 } },
      { text: p[1], options: { color: C.muted, fontSize: 11.5 } },
    ], {
      x: M + 0.24, y: yy, w: 5.3, h: 0.56,
      fontFace: F_BODY, valign: "top", margin: 0, fit: "none",
    });
  });

  const r = card(s, { x: 6.15, y: TOP, w: 3.3, h: 3.35 });
  r.addText("为什么要专家和技能？", {
    x: 0.3, y: 0.24, w: 2.7, h: 0.34,
    fontFace: F_BODY, fontSize: 13, bold: true, color: C.ink, margin: 0, fit: "none",
  });
  r.addText("×", {
    x: 0.3, y: 0.78, w: 0.34, h: 0.34,
    fontFace: F_BODY, fontSize: 20, bold: true, color: "B4483A", align: "center", margin: 0, fit: "none",
  });
  r.addText([
    { text: "通用模型\n", options: { bold: true, color: C.text, fontSize: 12.5 } },
    { text: "不设边界，容易发散，难以复用。", options: { color: C.muted, fontSize: 11 } },
  ], {
    x: 0.76, y: 0.76, w: 2.3, h: 0.72,
    fontFace: F_BODY, lineSpacingMultiple: 1.2, margin: 0, fit: "none",
  });
  r.addText("√", {
    x: 0.3, y: 1.82, w: 0.34, h: 0.34,
    fontFace: F_BODY, fontSize: 18, bold: true, color: "2E7D5B", align: "center", margin: 0, fit: "none",
  });
  r.addText([
    { text: "专家 + 技能\n", options: { bold: true, color: C.text, fontSize: 12.5 } },
    { text: "划定范围、约束输出，更准确。", options: { color: C.muted, fontSize: 11 } },
  ], {
    x: 0.76, y: 1.8, w: 2.3, h: 0.72,
    fontFace: F_BODY, lineSpacingMultiple: 1.2, margin: 0, fit: "none",
  });
  r.addText("限制，不是能力不足，\n而是让输出稳定可控。", {
    x: 0.3, y: 2.7, w: 2.7, h: 0.62,
    fontFace: F_BODY, fontSize: 11.5, color: C.emberDeep, bold: true, lineSpacingMultiple: 1.25, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "专家不是更花哨的提示词，而是把某个岗位的专业判断固定下来：输入什么、按什么规则、输出什么格式。\n为什么强调这个？因为通用模型不设边界就会发散。划定范围之后，输出更受约束，也更准确。\n最关键的机制是：发动员工自己做专家。一线最懂业务，让他们把自己的活教给 AI。"
  );
  s.render();
}

// ============================================================
// 09 上下文不对齐
// ============================================================
{
  const s = contentPage("为什么吵架：上下文不对齐", "02 · 上下文");

  s.addText("大部分争吵，不是立场问题，\n是大家在用不同的上下文说话。", {
    x: M, y: 1.7, w: 8.8, h: 0.86,
    fontFace: F_TITLE, fontSize: 21, bold: true, color: C.ink, lineSpacingMultiple: 1.22, margin: 0, fit: "none",
  });

  const blocks = [
    ["各自的「事实」", "版本不同、口径不同、时间点不同"],
    ["AI 拉通上下文", "同一份事实、同一套数据、同一个背景"],
    ["再谈判断", "会议才真的在讨论同一件事"],
  ];
  const bw = 2.62;
  blocks.forEach((b, i) => {
    const x = M + i * (bw + 0.22);
    const cd = card(s, {
      x, y: 2.95, w: bw, h: 1.02,
      fill: i === 1 ? C.ink : C.white,
      line: i === 1 ? C.ink : C.line,
    });
    cd.addText(b[0], {
      x: 0.2, y: 0.14, w: bw - 0.4, h: 0.34,
      fontFace: F_BODY, fontSize: 13.5, bold: true, color: i === 1 ? C.cream : C.text, margin: 0, fit: "none",
    });
    cd.addText(b[1], {
      x: 0.2, y: 0.5, w: bw - 0.4, h: 0.44,
      fontFace: F_BODY, fontSize: 10.5, color: i === 1 ? "C0B5A7" : C.muted, lineSpacingMultiple: 1.2, margin: 0, fit: "none",
    });
    if (i < 2) {
      s.addShape(pres.shapes.RIGHT_ARROW, {
        x: x + bw + 0.025, y: 3.35, w: 0.17, h: 0.2,
        fill: { color: C.ember }, line: { width: 0 },
      });
    }
  });

  const chips = ["先对齐事实", "再讨论判断", "最后才谈立场"];
  chips.forEach((t, i) => {
    const x = M + i * 2.1;
    const ch = card(s, { x, y: 4.35, w: 1.95, h: 0.5, fill: "F1E7D9", line: "E7D8C4", radius: 0.25 });
    ch.addText(t, {
      x: 0, y: 0, w: 1.95, h: 0.5,
      fontFace: F_BODY, fontSize: 11.5, bold: true, color: C.emberDeep,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });
  s._realSlide.addNotes(
    "很多内耗看起来是人和人的矛盾，本质是上下文不对齐：你看的是上周的表，我看的是今天的数。\nAI 的价值不是替你拍板，而是先把大家拉到同一份事实前面。\n顺序不能反：事实 → 判断 → 立场。"
  );
  s.render();
}

// ============================================================
// 10 分隔：人人都是开发者
// ============================================================
divider("03", "人人都是开发者", "工具的门槛，应该由 AI 来抹平").render();

// ============================================================
// 11 员工手搓应用
// ============================================================
{
  const s = contentPage("员工手搓应用：CRM 只是开始", "03 · 应用");

  const stats = [
    ["人人会用", "不需要培训手册"],
    ["人人会建", "不需要懂代码"],
    ["0 等待", "不用排 IT 的期"],
  ];
  const sw = 2.83;
  stats.forEach((st, i) => {
    const x = M + i * (sw + 0.2);
    const cd = card(s, { x, y: TOP, w: sw, h: 1.1 });
    cd.addText(st[0], {
      x: 0.26, y: 0.16, w: sw - 0.5, h: 0.46,
      fontFace: F_TITLE, fontSize: 23, bold: true, color: C.ember, margin: 0, valign: "middle", fit: "none",
    });
    cd.addText(st[1], {
      x: 0.26, y: 0.64, w: sw - 0.5, h: 0.3,
      fontFace: F_BODY, fontSize: 11, color: C.muted, margin: 0, fit: "none",
    });
  });

  rows(s, [
    ["员工自己搭应用，CRM 是第一个样板", "从「提需求等排期」，变成「自己动手改」。"],
    ["门槛降到业务人员", "会用表格，就会建应用；AI 负责把想法变成系统。"],
    ["业务最懂业务", "工具不该等 IT，业务自己就能迭代。"],
  ], { x: M, y: 3.1, w: 8.8, gap: 0.66, leadSize: 13.5, descSize: 11 });
  s._realSlide.addNotes(
    "CRM 是员工自己手搓出来的，不是采购的。\n这件事的意义不在 CRM，而在证明：业务人员可以自己造工具。\n降低门槛，让人人都会用、人人都会建，IT 从交付者变成平台提供者。"
  );
  s.render();
}

// ============================================================
// 12 千人千面
// ============================================================
{
  const s = contentPage("一个应用，千人千面", "03 · 应用");

  bullets(s, [
    "原来不能改的通用型产品，现在全是个性化的",
    "一个应用，千人千面",
    "员工 AI 工作台：统一入口，个人内容",
    "仿 WorkBuddy：全面一致的体验",
    "Multica：开源底座，自己可控",
  ], { x: M, y: 1.76, w: 4.6, gap: 0.66, size: 12 });

  const mods = ["销售", "财务", "运营", "客服", "HR", "研发"];
  mods.forEach((m, i) => {
    const x = 5.5 + (i % 2) * 1.73;
    const y = 1.78 + Math.floor(i / 2) * 1.13;
    const cd = card(s, { x, y, w: 1.55, h: 0.98, radius: 0.06 });
    cd.addText(m, {
      x: 0, y: 0.16, w: 1.55, h: 0.34,
      fontFace: F_BODY, fontSize: 13, bold: true, color: C.text, align: "center", margin: 0, fit: "none",
    });
    cd.addText("专属工作台", {
      x: 0, y: 0.52, w: 1.55, h: 0.28,
      fontFace: F_BODY, fontSize: 9, color: C.muted, align: "center", margin: 0, fit: "none",
    });
    cd.addShape(pres.shapes.RECTANGLE, {
      x: 0, y: 0, w: 1.55, h: 0.05,
      fill: { color: i % 2 === 0 ? C.ember : C.gold }, line: { width: 0 },
    });
  });
  s._realSlide.addNotes(
    "过去买通用软件，最大的问题是「改不了」。现在底座换成可配置、可生成的方式，每个岗位都能有自己的界面。\n统一的是体验和入口（仿 WorkBuddy），个性化的是内容和流程。\nMultica 开源，意味着底座掌握在自己手里。"
  );
  s.render();
}

// ============================================================
// 13 分隔：一线实践
// ============================================================
divider("04", "一线实践", "财务与运营，先把 AI 用成同事").render();

// ============================================================
// 14 财务
// ============================================================
{
  const s = contentPage("财务：4 个会计 + 1 个财务 + 1 个 AI", "04 · 一线实践", { titleSize: 25 });

  const stats = [
    ["4", "会计"],
    ["1", "财务"],
    ["1", "AI"],
  ];
  stats.forEach((st, i) => {
    const x = M + i * 1.93;
    const cd = card(s, { x, y: TOP, w: 1.75, h: 1.24 });
    cd.addText(st[0], {
      x: 0, y: 0.08, w: 1.75, h: 0.7,
      fontFace: F_TITLE, fontSize: 34, bold: true, color: C.ember, align: "center", margin: 0, fit: "none",
    });
    cd.addText(st[1], {
      x: 0, y: 0.8, w: 1.75, h: 0.28,
      fontFace: F_BODY, fontSize: 11, color: C.muted, align: "center", margin: 0, fit: "none",
    });
  });

  const rc = card(s, { x: 6.5, y: TOP, w: 2.95, h: 1.24, fill: C.ink, line: C.ink });
  rc.addText("20 → 14", {
    x: 0, y: 0.1, w: 2.95, h: 0.6,
    fontFace: F_TITLE, fontSize: 28, bold: true, color: C.cream, align: "center", margin: 0, fit: "none",
  });
  rc.addText("年初 20 人，14 人转 BP / FDE", {
    x: 0, y: 0.72, w: 2.95, h: 0.34,
    fontFace: F_BODY, fontSize: 10.5, color: "C0B5A7", align: "center", margin: 0, fit: "none",
  });

  rows(s, [
    ["财务自己搭工作台", "不再等供应商排期，流程自己改。"],
    ["14 人转做 BP / FDE", "从核算走向业务，深入一线。"],
    ["「要不你来」", "财务也可以做业务了。"],
  ], { x: M, y: 3.2, w: 8.8, gap: 0.63, leadSize: 13.5, descSize: 11 });
  s._realSlide.addNotes(
    "财务是最典型的例子：年初 20 人，现在 4 个会计 + 1 个财务 + 1 个 AI，14 人转去做 BP / FDE。\n注意：不是简单裁人，而是把人从核算里释放出来，压到业务一线。\n「要不你来」这句话很关键——财务开始对经营结果负责，而不只是记账。"
  );
  s.render();
}

// ============================================================
// 15 运营
// ============================================================
{
  const s = contentPage("运营：把几万个客户装进 AI", "04 · 一线实践");

  s.addText("几万", {
    x: M, y: 1.68, w: 2.0, h: 0.68,
    fontFace: F_TITLE, fontSize: 36, bold: true, color: C.ember, margin: 0, fit: "none",
  });
  s.addText("个客户，跑在 SaaS 上", {
    x: 2.35, y: 1.86, w: 3.2, h: 0.36,
    fontFace: F_BODY, fontSize: 13, color: C.muted, margin: 0, fit: "none",
  });

  bullets(s, [
    "项目、Multica、工单、Agent，串成一条线",
    "任务与客户管理，都跑在同一个系统里",
    "启动「人和 AI 协作」最难，用教程 Agent 降低门槛",
    "让 AI 自进化，直接对接客户，以客户为中心",
  ], { x: M, y: 2.62, w: 5.4, gap: 0.6, size: 11.5 });

  const r = card(s, { x: 6.15, y: TOP, w: 3.3, h: 3.38, fill: C.ink, line: C.ink });
  r.addText("客户信息量太大，\n岗位和员工装不下。", {
    x: 0.3, y: 0.28, w: 2.7, h: 0.8,
    fontFace: F_TITLE, fontSize: 16.5, bold: true, color: C.cream, lineSpacingMultiple: 1.25, margin: 0, fit: "none",
  });
  r.addText("AI 可以全部装进去。", {
    x: 0.3, y: 1.18, w: 2.7, h: 0.36,
    fontFace: F_BODY, fontSize: 13, bold: true, color: C.gold, margin: 0, fit: "none",
  });
  r.addShape(pres.shapes.RECTANGLE, {
    x: 0.3, y: 1.72, w: 0.5, h: 0.05,
    fill: { color: C.ember }, line: { width: 0 },
  });
  r.addText("把服务和交付做到极致。", {
    x: 0.3, y: 1.95, w: 2.7, h: 0.4,
    fontFace: F_BODY, fontSize: 13, bold: true, color: C.cream, margin: 0, fit: "none",
  });
  r.addText("客户的每一个需求都被接住，\n才叫以客户为中心。", {
    x: 0.3, y: 2.42, w: 2.7, h: 0.7,
    fontFace: F_BODY, fontSize: 11, color: "C0B5A7", lineSpacingMultiple: 1.3, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "运营面对的是几万个 SaaS 客户，信息量远超任何岗位能掌握的上限。\n做法是把项目、工单、客户管理都交给 Agent 体系，让 AI 直接对接客户、自进化。\n真正的难点不是模型能力，而是启动——人和 AI 协作的第一步很难，所以用教程 Agent 把门槛降下来。"
  );
  s.render();
}

// ============================================================
// 16 公司只剩两种人
// ============================================================
{
  const s = contentPage("公司只剩两种人", "04 · 一线实践");

  const left = card(s, { x: M, y: 1.78, w: 4.35, h: 1.98 });
  left.addText("做决策的人", {
    x: 0.34, y: 0.3, w: 3.7, h: 0.44,
    fontFace: F_TITLE, fontSize: 21, bold: true, color: C.ink, margin: 0, fit: "none",
  });
  left.addText("判断方向、承担结果。\n把服务和交付做到极致。", {
    x: 0.34, y: 0.88, w: 3.7, h: 0.8,
    fontFace: F_BODY, fontSize: 12.5, color: C.muted, lineSpacingMultiple: 1.35, margin: 0, fit: "none",
  });

  const right = card(s, { x: 5.0, y: 1.78, w: 4.45, h: 1.98, fill: C.ink, line: C.ink });
  right.addText("AI 无法替代的人", {
    x: 0.34, y: 0.3, w: 3.8, h: 0.44,
    fontFace: F_TITLE, fontSize: 21, bold: true, color: C.cream, margin: 0, fit: "none",
  });
  right.addText("定规则、做设计。\n决定「什么值得做、什么不能做」。", {
    x: 0.34, y: 0.88, w: 3.8, h: 0.8,
    fontFace: F_BODY, fontSize: 12.5, color: "C0B5A7", lineSpacingMultiple: 1.35, margin: 0, fit: "none",
  });

  const q = card(s, { x: M, y: 3.98, w: CW, h: 0.95, fill: "F1E7D9", line: "E7D8C4" });
  q.addText("团队只有一个人，也创新出了 AI 服务——智慧，仍然只从人身上长出来。", {
    x: 0.34, y: 0, w: CW - 0.68, h: 0.95,
    fontFace: F_TITLE, fontSize: 15.5, bold: true, color: C.ink, valign: "middle", margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "当 AI 把执行层吃掉之后，公司里只剩两类人：做决策的人，和 AI 无法替代的人。\n后者不是「会写提示词」，而是能定规则、做设计的人。\n有个真实案例：那个创新出 AI 服务的团队，只有一个人。"
  );
  s.render();
}

// ============================================================
// 17 分隔：落地与第二曲线
// ============================================================
divider("05", "落地与第二曲线", "先活下来，再谈增长").render();

// ============================================================
// 18 从问题出发
// ============================================================
{
  const s = contentPage("从问题出发，不能速成", "05 · 落地与第二曲线");

  const items = [
    ["数据不进来，AI 一步也动不了", "先把信息入口建起来，再谈智能。"],
    ["中后台人多，先用 AI 算工资", "从最痛、最具体的场景切入。"],
    ["模型在云端，先做脱敏", "再讨论 AI 主权与数据边界。"],
    ["不能速成，是持续过程", "先解决什么问题，从问题出发。"],
  ];
  items.forEach((it, i) => {
    const x = M + (i % 2) * 4.48;
    const y = 1.74 + Math.floor(i / 2) * 1.36;
    const cd = card(s, { x, y, w: 4.32, h: 1.2 });
    cd.addText(it[0], {
      x: 0.3, y: 0.18, w: 3.75, h: 0.42,
      fontFace: F_BODY, fontSize: 14, bold: true, color: C.text, margin: 0, fit: "none",
    });
    cd.addText(it[1], {
      x: 0.3, y: 0.64, w: 3.75, h: 0.4,
      fontFace: F_BODY, fontSize: 11, color: C.muted, margin: 0, fit: "none",
    });
  });

  s.addText("经营数据与 CRM 数据，才是最关键的资产。", {
    x: M, y: 4.56, w: 8.8, h: 0.36,
    fontFace: F_BODY, fontSize: 14, bold: true, color: C.emberDeep, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "AI 转型不是买个大模型就完了。数据不进来，它一步也动不了。\n切入点要选最痛的地方，比如中后台人多，就先让 AI 算工资。\n别指望速成，这是个持续过程；模型在云端，脱敏和 AI 主权要提前想清楚。\n最关键的两类数据：经营数据和 CRM 数据。"
  );
  s.render();
}

// ============================================================
// 19 先活下来
// ============================================================
{
  const s = contentPage("先活下来：降本 → 转型 → 增效", "05 · 落地与第二曲线", { titleSize: 27 });

  const steps = [
    ["降本", C.ink2, C.cream],
    ["转型", C.ink2, C.cream],
    ["AI Native", C.ember, C.white],
    ["增效", C.gold, C.ink],
  ];
  steps.forEach((st, i) => {
    const x = M + i * 2.08;
    const sh = s.addShape(pres.shapes.CHEVRON, {
      x, y: 1.76, w: 2.07, h: 0.92,
      fill: { color: st[1] }, line: { color: st[1], width: 0 },
    });
    sh.addText(st[0], {
      x: 0.12, y: 0, w: 1.75, h: 0.92,
      fontFace: F_BODY, fontSize: 14.5, bold: true, color: st[2],
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });

  const c1 = card(s, { x: M, y: 2.96, w: 4.35, h: 1.04 });
  c1.addText("结果", {
    x: 0.3, y: 0.14, w: 1.2, h: 0.28,
    fontFace: F_BODY, fontSize: 10.5, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  c1.addText("业绩降下来了，费用下降了，利润改善了。", {
    x: 0.3, y: 0.44, w: 3.75, h: 0.5,
    fontFace: F_BODY, fontSize: 13, bold: true, color: C.text, margin: 0, fit: "none",
  });

  const c2 = card(s, { x: 5.02, y: 2.96, w: 4.43, h: 1.04 });
  c2.addText("认知", {
    x: 0.3, y: 0.14, w: 1.2, h: 0.28,
    fontFace: F_BODY, fontSize: 10.5, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });
  c2.addText("本体（Ontology）是一家企业的语言。", {
    x: 0.3, y: 0.44, w: 3.85, h: 0.5,
    fontFace: F_BODY, fontSize: 13, bold: true, color: C.text, margin: 0, fit: "none",
  });

  s.addText("先活下来，再谈「神功」；先做减法，再做乘法。", {
    x: M, y: 4.28, w: 8.8, h: 0.4,
    fontFace: F_TITLE, fontSize: 15.5, bold: true, color: C.emberDeep, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "顺序很重要：先降本，再转型，做到 AI Native，最后才是增效。\n先把成本降下来、利润改善，公司活下来，才有资格谈「神功」和「武林高手」。\n本体（Ontology）是企业的语言——把业务概念、规则、数据关系定义清楚，AI 才真正懂这家公司。"
  );
  s.render();
}

// ============================================================
// 20 导入顺序与关键人
// ============================================================
{
  const s = contentPage("导入顺序：找一个能被夸奖的切入点", "05 · 落地与第二曲线", { titleSize: 26 });

  const items = [
    ["一个切入点", "先让员工夸系统好用，再谈全面推广。"],
    ["FDE 深入客户", "参与经营分析会，不在总部拍脑袋。"],
    ["老板亲自推", "AI 转型的关键是老板，不是 IT 部门。"],
  ];
  items.forEach((it, i) => {
    const y = 1.74 + i * 0.86;
    s.addText(String(i + 1), {
      x: M, y: y - 0.03, w: 0.55, h: 0.6,
      fontFace: F_TITLE, fontSize: 26, bold: true, color: C.ember, margin: 0, fit: "none",
    });
    s.addText(it[0], {
      x: 1.15, y, w: 2.5, h: 0.34,
      fontFace: F_BODY, fontSize: 15.5, bold: true, color: C.text, margin: 0, valign: "middle", fit: "none",
    });
    s.addText(it[1], {
      x: 3.75, y, w: 5.5, h: 0.34,
      fontFace: F_BODY, fontSize: 12, color: C.muted, margin: 0, valign: "middle", fit: "none",
    });
  });

  const q = card(s, { x: M, y: 4.42, w: CW, h: 0.66, fill: "F1E7D9", line: "E7D8C4" });
  q.addText("先让系统被喜欢，再让系统被依赖。", {
    x: 0.34, y: 0, w: CW - 0.68, h: 0.66,
    fontFace: F_TITLE, fontSize: 15, bold: true, color: C.ink, valign: "middle", margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "导入顺序是成败关键。不要一上来就全面铺开，先找一个切入点，让员工自己说「这个好用」。\nFDE 必须深入客户，参加客户的经营分析会，否则做出来的东西不解决真问题。\n最后一句：AI 转型的关键是老板。老板不下场，这件事推不动。"
  );
  s.render();
}

// ============================================================
// 21 第二曲线
// ============================================================
{
  const s = contentPage("第二曲线：卖结果，不卖工具", "05 · 落地与第二曲线");

  s.addText("面向企业 FDE，做「大脑」的生意", {
    x: M, y: 1.66, w: 4.7, h: 0.4,
    fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.text, margin: 0, fit: "none",
  });

  const chips = ["利益大", "交付重", "市场极大", "效果极明显"];
  chips.forEach((t, i) => {
    const x = M + (i % 2) * 2.2;
    const y = 2.18 + Math.floor(i / 2) * 1.08;
    const cd = card(s, { x, y, w: 2.05, h: 0.94 });
    cd.addText(t, {
      x: 0, y: 0, w: 2.05, h: 0.94,
      fontFace: F_BODY, fontSize: 14.5, bold: true, color: C.ember,
      align: "center", valign: "middle", margin: 0, fit: "none",
    });
  });
  s.addText("值得战略投入，成为第二曲线。", {
    x: M, y: 4.42, w: 4.6, h: 0.4,
    fontFace: F_BODY, fontSize: 12, bold: true, color: C.muted, margin: 0, fit: "none",
  });

  const r = card(s, { x: 5.3, y: TOP, w: 4.15, h: 3.35, fill: C.ink, line: C.ink });
  const lines = [
    ["卖结果，不卖工具", "AI 时代，只有直接拿到结果的商业模式。"],
    ["品牌是护城河", "品牌与信任在前，系统只是门槛。"],
    ["未来是合伙人制", "人的价值变大了，不是变小了。"],
  ];
  lines.forEach((ln, i) => {
    const yy = 0.34 + i * 1.0;
    r.addText(ln[0], {
      x: 0.34, y: yy, w: 3.5, h: 0.34,
      fontFace: F_BODY, fontSize: 14, bold: true, color: C.cream, margin: 0, fit: "none",
    });
    r.addText(ln[1], {
      x: 0.34, y: yy + 0.36, w: 3.5, h: 0.5,
      fontFace: F_BODY, fontSize: 11, color: "C0B5A7", lineSpacingMultiple: 1.25, margin: 0, fit: "none",
    });
    if (i < lines.length - 1) {
      r.addShape(pres.shapes.RECTANGLE, {
        x: 0.34, y: yy + 0.88, w: 3.4, h: 0.01,
        fill: { color: "3A4048" }, line: { width: 0 },
      });
    }
  });
  s._realSlide.addNotes(
    "这是门什么生意？面向企业 FDE、做企业大脑的生意。\n四个特征：利益大、交付重、市场极大、效果极明显——所以值得战略投入，做成第二曲线。\n商业模式的转变：从卖工具，到卖结果。AI 时代只有直接拿到结果的模式才成立。\n品牌和信任是护城河，系统只是门槛；未来是合伙人制，人的价值反而更大。"
  );
  s.render();
}

// ============================================================
// 22 先团结谁，打到谁
// ============================================================
{
  const s = contentPage("先团结谁，打到谁", "05 · 落地与第二曲线");

  s.addText("战略就是听老板的。", {
    x: M, y: 1.68, w: 8.8, h: 0.62,
    fontFace: F_TITLE, fontSize: 30, bold: true, color: C.ink, charSpacing: 1, margin: 0, fit: "none",
  });
  s.addText("没共识，也要推。", {
    x: M, y: 2.3, w: 8.8, h: 0.62,
    fontFace: F_TITLE, fontSize: 30, bold: true, color: C.ember, charSpacing: 1, margin: 0, fit: "none",
  });

  const c1 = card(s, { x: M, y: 3.2, w: 4.35, h: 1.05 });
  c1.addText("先团结谁", {
    x: 0.3, y: 0.14, w: 3.7, h: 0.32,
    fontFace: F_BODY, fontSize: 13.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  c1.addText("愿意先用、能出结果的人。", {
    x: 0.3, y: 0.52, w: 3.7, h: 0.34,
    fontFace: F_BODY, fontSize: 11.5, color: C.muted, margin: 0, fit: "none",
  });

  const c2 = card(s, { x: 5.02, y: 3.2, w: 4.43, h: 1.05 });
  c2.addText("打到谁", {
    x: 0.3, y: 0.14, w: 3.8, h: 0.32,
    fontFace: F_BODY, fontSize: 13.5, bold: true, color: C.text, margin: 0, fit: "none",
  });
  c2.addText("最痛、最影响经营的问题。", {
    x: 0.3, y: 0.52, w: 3.8, h: 0.34,
    fontFace: F_BODY, fontSize: 11.5, color: C.muted, margin: 0, fit: "none",
  });

  s.addText("按公司实际选择，按公司实际推动。", {
    x: M, y: 4.48, w: 8.8, h: 0.34,
    fontFace: F_BODY, fontSize: 12, color: C.emberDeep, bold: true, margin: 0, fit: "none",
  });
  s._realSlide.addNotes(
    "最后落到执行：先团结谁、打到谁，要按公司实际情况选，不要照搬别人的顺序。\n但有一点是硬的：战略就是听老板的，没共识也要推。\n这不是讲权力，而是讲一件事——转型需要有人承担不确定性。"
  );
  s.render();
}

// ============================================================
// 23 结尾
// ============================================================
{
  const s = pres.addSlide();
  s.background = { color: C.ink };
  s.addShape(pres.shapes.OVAL, {
    x: 6.2, y: 1.9, w: 3.5, h: 3.5,
    fill: { color: C.ember, transparency: 89 }, line: { width: 0 },
  });
  s.addShape(pres.shapes.RECTANGLE, {
    x: 0.75, y: 1.95, w: 0.85, h: 0.06,
    fill: { color: C.ember }, line: { width: 0 },
  });
  s.addText("谢谢", {
    x: 0.75, y: 2.15, w: 5, h: 0.9,
    fontFace: F_TITLE, fontSize: 46, bold: true, color: C.cream, charSpacing: 3, margin: 0, fit: "none",
  });
  s.addText("AI 不是工具，是同事。", {
    x: 0.78, y: 3.1, w: 6, h: 0.44,
    fontFace: F_TITLE, fontSize: 18, color: "C9BFB2", charSpacing: 1, margin: 0, fit: "none",
  });
  s._realSlide.addNotes("结束。留时间给提问，重点可以展开：你们公司第一刀会切在哪里。");
  s.render();
}

// ============================================================
// 输出
// ============================================================
pres.writeFile({ fileName: "AI_Native组织_内部汇报.pptx" }).then((f) => {
  console.log("OK: " + f);
});
