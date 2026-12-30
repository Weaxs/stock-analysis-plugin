import { chartTools, table } from "./charts.js";
import { fmtPct, fixed } from "./format.js";
import type { IncomeFlowData, IncomeFlowOpex, IncomeFlowPeriod, IncomeFlowSegment } from "../fundamentals.js";
import { el, svgEl } from "./dom.js";
import { api } from "./io.js";

// Theme-aware CSS variables (defined in style.css for both light and dark modes)
const PALETTE = {
  revNode: "var(--sankey-rev-node, #666666)",
  revLink: "var(--sankey-rev-link, #c3c3c3)",
  profitNode: "var(--sankey-profit-node, #00a651)",
  profitLink: "var(--sankey-profit-link, #9be0b5)",
  otherNode: "var(--sankey-other-node, #00a651)",
  otherLink: "var(--sankey-other-link, #a7e3bd)",
  costNode: "var(--sankey-cost-node, #cf0f56)",
  costLink: "var(--sankey-cost-link, #ef9ab2)",
  mutedNode: "var(--sankey-muted-node, #64748b)",
  mutedLink: "var(--sankey-muted-link, #cbd5e1)",
} as const;

export function fmtFlowAmount(value: number | null | undefined, currency: string | null): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const sign = value < 0 ? "-" : "";
  const abs = Math.abs(value);
  const cny = currency === "CNY" || currency === "RMB";
  const sym = currency === "USD" ? "$" : currency === "HKD" ? "HK$" : cny ? "¥" : currency ? `${currency} ` : "";
  if (cny) {
    if (abs >= 1e8) return `${sign}${sym}${(abs / 1e8).toFixed(abs >= 1e10 ? 1 : 2)}亿`;
    if (abs >= 1e4) return `${sign}${sym}${(abs / 1e4).toFixed(1)}万`;
    return `${sign}${sym}${abs.toFixed(0)}`;
  }
  if (abs >= 1e9) return `${sign}${sym}${(abs / 1e9).toFixed(abs >= 1e10 ? 1 : 2)}B`;
  if (abs >= 1e6) return `${sign}${sym}${(abs / 1e6).toFixed(1)}M`;
  if (abs >= 1e3) return `${sign}${sym}${(abs / 1e3).toFixed(1)}K`;
  return `${sign}${sym}${abs.toFixed(0)}`;
}

function fmtYoy(yoy: number | null | undefined): string {
  if (yoy == null || !Number.isFinite(yoy)) return "";
  return "同比 " + fmtPct(yoy);
}

function fmtSub(pct: number | null | undefined, yoy: number | null | undefined, label = "占比"): string {
  return pct != null && Number.isFinite(pct) ? label + " " + pct.toFixed(2) + "%" : fmtYoy(yoy);
}

function charWidth(ch: string): number {
  return ch.charCodeAt(0) > 127 ? 12.6 : 7.0;
}

function textWidth(s: string): number {
  let w = 0;
  for (const ch of s) w += charWidth(ch);
  return w;
}

function truncateToWidth(text: string, maxPx: number): string {
  if (textWidth(text) <= maxPx) return text;
  let out = "";
  let w = 0;
  const limit = Math.max(12, maxPx - 10);
  for (const ch of text) {
    const cw = charWidth(ch);
    if (w + cw > limit) break;
    out += ch;
    w += cw;
  }
  return `${out}…`;
}

/** Wrap both spaced Latin and non-spaced CJK names into at most 2 lines fitting within `maxPx`. */
export function wrapLabel(text: string, maxPx = 112): string[] {
  const trimmed = text.trim();
  if (!trimmed || textWidth(trimmed) <= maxPx) return [trimmed];

  if (trimmed.includes(" ")) {
    const words = trimmed.split(/\s+/);
    if (words.length >= 2 && textWidth(words[0]) <= maxPx) {
      const target = Math.min(textWidth(trimmed) / 2, maxPx);
      let bestIdx = 1;
      let bestDiff = Infinity;
      let acc = 0;
      for (let i = 0; i < words.length - 1; i++) {
        acc += textWidth(words[i]) + (i > 0 ? 7.0 : 0);
        if (i > 0 && acc > maxPx) break;
        const diff = Math.abs(acc - target);
        if (diff < bestDiff) {
          bestDiff = diff;
          bestIdx = i + 1;
        }
      }
      const l1 = truncateToWidth(words.slice(0, bestIdx).join(" "), maxPx);
      const l2 = truncateToWidth(words.slice(bestIdx).join(" "), maxPx);
      return [l1, l2];
    }
  }

  // CJK or single long token: break before crossing maxPx so line 1 never drops characters
  const chars = [...trimmed];
  const half = Math.min(textWidth(trimmed) / 2, maxPx);
  let split = 1;
  let w = 0;
  for (let i = 0; i < chars.length - 1; i++) {
    const cw = charWidth(chars[i]);
    if (i > 0 && w + cw > maxPx) break;
    w += cw;
    split = i + 1;
    if (w >= half) break;
  }
  const first = truncateToWidth(chars.slice(0, split).join(""), maxPx);
  const second = truncateToWidth(chars.slice(split).join(""), maxPx);
  return second ? [first, second] : [first];
}

function labelHalfHeight(label: string, sub: string, maxLabelPx: number, backdrop = false): number {
  const lineCount = wrapLabel(label, maxLabelPx).length + 1 + (sub ? 1 : 0);
  return (lineCount * 15) / 2 + (backdrop ? 4 : 0);
}

function nodeBottomExtent(y: number, h: number, halfH: number, offset = 0): number {
  return Math.max(y + h, y + h / 2 + halfH + offset);
}

function minYForClearance(prevBottom: number, h: number, halfH: number, gap: number, offset = 0): number {
  return Math.max(prevBottom + gap, prevBottom + gap + halfH - offset - h / 2);
}

function compressOpex(items: IncomeFlowOpex[], revenue: number | null): IncomeFlowOpex[] {
  if (items.length <= 5) return items;
  // Pull any existing residual "other_opex" into the tail bucket so we never render two "其他营业费用" bars.
  const named = items.filter(item => item.key !== "other_opex");
  const existingOther = items.filter(item => item.key === "other_opex");
  const head = named.slice(0, 4);
  const tail = [...named.slice(4), ...existingOther];
  if (!tail.length) return head;
  const tailAmt = tail.reduce((acc, item) => acc + item.amount, 0);
  head.push({
    key: "other_opex",
    label: "其他营业费用",
    amount: tailAmt,
    pct: revenue && revenue > 0 ? Math.round((tailAmt / revenue) * 10000) / 100 : null,
    yoy: null,
  });
  return head;
}

export interface SankeyNodeSpec {
  id: string;
  label: string;
  amount: number;
  sub: string;
  yoy?: number | null;
  color: string;
  x: number;
  y: number;
  w: number;
  h: number;
  side: "left" | "right";
  maxLabelPx: number;
  backdrop?: boolean;
  labelYOffset?: number;
}

export interface SankeyRibbonSpec {
  from: string;
  to: string;
  x0: number;
  y0a: number;
  y0b: number;
  x1: number;
  y1a: number;
  y1b: number;
  color: string;
  label: string;
}

export interface SankeyLayout {
  width: number;
  height: number;
  nodes: SankeyNodeSpec[];
  ribbons: SankeyRibbonSpec[];
}

interface LayoutCtx {
  period: IncomeFlowPeriod;
  currency: string | null;
  width: number;
  barW: number;
  rev: number;
  revY: number;
  revH: number;
  hasSegs: boolean;
  hasSubSegs: boolean;
  xSub: number;
  xSeg: number;
  xRev: number;
  xGross: number;
  xOp: number;
  xNet: number;
  rightLabelMax: number;
  visH: (v: number) => number;
  nodes: SankeyNodeSpec[];
  ribbons: SankeyRibbonSpec[];
  bottomY: number;
}

interface SpineSource {
  id: string;
  x: number;
  y: number;
  h: number;
  amount: number;
  revCostSplitY: number;
  pendingCost: { amount: number; h: number } | null;
}

function ribbonPath(x0: number, y0a: number, y0b: number, x1: number, y1a: number, y1b: number): string {
  const dx = x1 - x0;
  const c1 = x0 + dx * 0.5;
  const c2 = x1 - dx * 0.5;
  return [
    `M ${x0.toFixed(1)} ${y0a.toFixed(1)}`,
    `C ${c1.toFixed(1)} ${y0a.toFixed(1)}, ${c2.toFixed(1)} ${y1a.toFixed(1)}, ${x1.toFixed(1)} ${y1a.toFixed(1)}`,
    `L ${x1.toFixed(1)} ${y1b.toFixed(1)}`,
    `C ${c2.toFixed(1)} ${y1b.toFixed(1)}, ${c1.toFixed(1)} ${y0b.toFixed(1)}, ${x0.toFixed(1)} ${y0b.toFixed(1)}`,
    "Z",
  ].join(" ");
}

function hasRenderableSegments(period: IncomeFlowPeriod): boolean {
  return Boolean(period.segments_exact && period.segments.length >= 2);
}

/** Stage 1: Left-side revenue segments (with optional 2-level sub-segments + fanned stairstep for small items). */
function layoutSegments(ctx: LayoutCtx): void {
  if (!ctx.hasSegs) return;
  const { period, currency, barW, revY, revH, xSub, xSeg, xRev, hasSubSegs, nodes, ribbons } = ctx;
  const segSum = period.segments.reduce((acc, s) => acc + s.amount, 0);
  const normDenom = Math.max(segSum, 1);
  let revInCursor = revY;

  const segEntries = period.segments.map((seg, idx) => {
    const sliceH = revH * (seg.amount / normDenom);
    const targetY = revInCursor;
    revInCursor += sliceH;
    return { seg, idx, sliceH, targetY };
  });

  const smallEntries = segEntries.filter(e => e.sliceH < 20);
  let prevSegBottom = -Infinity;
  let prevKidBottom = -Infinity;

  segEntries.forEach(({ seg, idx, sliceH, targetY }) => {
    const id = `seg-${idx}`;
    const nodeH = Math.max(1.4, sliceH);
    const isSmall = sliceH < 20;
    const hasKids = (seg.children?.length ?? 0) >= 2;
    const smallRank = isSmall ? smallEntries.findIndex(e => e.idx === idx) : -1;

    let nodeX = xSeg;
    if (isSmall && !hasKids && segEntries.length >= 3) {
      const minX = hasSubSegs ? 210 : 196;
      const maxX = xRev - 110;
      const t = smallEntries.length > 1 ? smallRank / (smallEntries.length - 1) : 0;
      nodeX = Math.round(minX + (maxX - minX) * t);
    }

    const segSub = fmtSub(seg.pct, seg.yoy);
    const segLabelMax = hasKids ? Math.max(88, nodeX - (xSub + barW + 20)) : Math.max(100, nodeX - 16);
    const segHalfH = labelHalfHeight(seg.name, segSub, segLabelMax, hasKids);

    let nodeY: number;
    if (idx === 0) {
      nodeY = targetY - (hasKids ? 30 : 18);
    } else {
      const desiredY = targetY + (isSmall ? 26 + smallRank * 36 : 18);
      nodeY = Math.max(desiredY, minYForClearance(prevSegBottom, nodeH, segHalfH, 12));
    }

    nodes.push({
      id,
      label: seg.name,
      amount: seg.amount,
      sub: segSub, yoy: seg.yoy,
      color: PALETTE.revNode,
      x: nodeX,
      y: nodeY,
      w: barW,
      h: nodeH,
      side: "left",
      maxLabelPx: segLabelMax,
      backdrop: hasKids,
    });

    ribbons.push({
      from: id,
      to: "revenue",
      x0: nodeX + barW,
      y0a: nodeY,
      y0b: nodeY + nodeH,
      x1: xRev,
      y1a: targetY,
      y1b: targetY + sliceH,
      color: PALETTE.revLink,
      label: `${seg.name} → 总营收 ${fmtFlowAmount(seg.amount, currency)}`,
    });

    let localBottom = nodeBottomExtent(nodeY, nodeH, segHalfH);
    if (hasKids && seg.children) {
      const kids: IncomeFlowSegment[] = seg.children;
      const kidSum = kids.reduce((acc, k) => acc + k.amount, 0) || 1;
      const kidGap = 14;
      const kidLabelMax = xSub - 16;
      const kidMeta = kids.map(k => {
        const kidSliceH = nodeH * (k.amount / kidSum);
        const kidNodeH = Math.max(1.4, kidSliceH);
        const kidSub = fmtSub(k.pct, k.yoy);
        const kidHalfH = labelHalfHeight(k.name, kidSub, kidLabelMax);
        const span = Math.max(kidNodeH, kidHalfH * 2);
        return { kid: k, kidSliceH, kidNodeH, kidSub, kidHalfH, span };
      });
      const totalKidSpan = kidMeta.reduce((acc, m) => acc + m.span, 0) + kidGap * (kids.length - 1);
      // Clear both previous sub-segments and any prior staggered segment above this parent.
      const firstHalfH = kidMeta[0].kidHalfH;
      const firstNodeH = kidMeta[0].kidNodeH;
      const clearPrev = Math.max(
        minYForClearance(prevKidBottom, firstNodeH, firstHalfH, kidGap),
        idx > 0 ? minYForClearance(prevSegBottom, firstNodeH, firstHalfH, 16) : -Infinity,
      );
      let kidY = Math.max(nodeY + (nodeH - totalKidSpan) / 2 + Math.max(0, firstHalfH - firstNodeH / 2), clearPrev);
      let parentCursor = nodeY;
      kidMeta.forEach(({ kid, kidSliceH, kidNodeH, kidSub, kidHalfH }, kIdx) => {
        if (kIdx > 0) {
          kidY = minYForClearance(prevKidBottom, kidNodeH, kidHalfH, kidGap);
        }
        const kidId = `${id}-sub-${kIdx}`;
        nodes.push({
          id: kidId,
          label: kid.name,
          amount: kid.amount,
          sub: kidSub, yoy: kid.yoy,
          color: PALETTE.revNode,
          x: xSub,
          y: kidY,
          w: barW,
          h: kidNodeH,
          side: "left",
          maxLabelPx: kidLabelMax,
        });
        ribbons.push({
          from: kidId,
          to: id,
          x0: xSub + barW,
          y0a: kidY,
          y0b: kidY + kidNodeH,
          x1: nodeX,
          y1a: parentCursor,
          y1b: parentCursor + kidSliceH,
          color: PALETTE.revLink,
          label: `${kid.name} → ${seg.name} ${fmtFlowAmount(kid.amount, currency)}`,
        });
        parentCursor += kidSliceH;
        const kidEnd = nodeBottomExtent(kidY, kidNodeH, kidHalfH);
        prevKidBottom = Math.max(prevKidBottom, kidEnd);
        localBottom = Math.max(localBottom, kidEnd);
      });
    }

    prevSegBottom = localBottom;
    ctx.bottomY = Math.max(ctx.bottomY, localBottom + 14);
  });
}

/** Stage 2: Gross profit (steps gently up-right) and reserved Cost of revenue metadata. */
function layoutGrossStage(ctx: LayoutCtx): SpineSource {
  const { period, currency, barW, rev, revY, revH, xRev, xGross, visH, nodes, ribbons } = ctx;
  if (period.is_financial_like || period.gross_profit == null || period.gross_profit <= 0) {
    return { id: "revenue", x: xRev + barW, y: revY, h: revH, amount: rev, revCostSplitY: revY + revH, pendingCost: null };
  }

  const gp = period.gross_profit;
  const cost = Math.max(0, period.cost_of_revenue ?? (rev - gp));
  const gpH = visH(gp);
  const gpY = revY - 22;

  nodes.push({
    id: "gross",
    label: "毛利",
    amount: gp,
    sub: fmtSub(period.gross_margin, period.gross_yoy, "毛利率"), yoy: period.gross_yoy,
    color: PALETTE.profitNode,
    x: xGross,
    y: gpY,
    w: barW,
    h: gpH,
    side: "right",
    maxLabelPx: 112,
    backdrop: true,
  });

  const revSplit = revH * (gp / Math.max(rev, gp + cost, 1));
  const revCostSplitY = revY + revSplit;
  ribbons.push({
    from: "revenue",
    to: "gross",
    x0: xRev + barW,
    y0a: revY,
    y0b: revCostSplitY,
    x1: xGross,
    y1a: gpY,
    y1b: gpY + gpH,
    color: PALETTE.profitLink,
    label: `总营收 → 毛利 ${fmtFlowAmount(gp, currency)}`,
  });

  return {
    id: "gross",
    x: xGross + barW,
    y: gpY,
    h: gpH,
    amount: gp,
    revCostSplitY,
    pendingCost: cost > 0 ? { amount: cost, h: visH(cost) } : null,
  };
}

/** Stage 3: Operating profit, Net profit, top Interest & other inflow, and tax/interest outflows. */
function layoutOperatingAndNet(
  ctx: LayoutCtx,
  src: SpineSource,
  opexSum: number,
  otherIn: number,
  otherOut: number,
): { opIncY: number; opIncH: number; opShareH: number; rightBottom: number } {
  const { period, currency, barW, rev, xOp, xNet, rightLabelMax, visH, nodes, ribbons } = ctx;
  const opInc = period.operating_income!;
  const opIncH = visH(opInc);
  const opIncY = src.y - 28;

  nodes.push({
    id: "operating",
    label: "营业利润",
    amount: opInc,
    sub: fmtSub(period.operating_margin, period.operating_yoy, "营业利润率"), yoy: period.operating_yoy,
    color: PALETTE.profitNode,
    x: xOp,
    y: opIncY,
    w: barW,
    h: opIncH,
    side: "right",
    maxLabelPx: 112,
    backdrop: true,
  });

  const opShareH = src.h * (opInc / Math.max(src.amount, opInc + opexSum, 1));
  ribbons.push({
    from: src.id,
    to: "operating",
    x0: src.x,
    y0a: src.y,
    y0b: src.y + opShareH,
    x1: xOp,
    y1a: opIncY,
    y1b: opIncY + opIncH,
    color: PALETTE.profitLink,
    label: `${src.id === "gross" ? "毛利" : "总营收"} → 营业利润 ${fmtFlowAmount(opInc, currency)}`,
  });

  const netInc = period.net_income!;
  const netH = visH(netInc);

  const finalOutflows: Array<{ id: string; label: string; amount: number; sub: string; yoy?: number | null; color: string; linkColor: string }> = [];
  if (period.tax != null && period.tax > 0) {
    finalOutflows.push({
      id: "tax",
      label: "所得税",
      amount: period.tax,
      sub: fmtSub(period.tax_pct, period.tax_yoy), yoy: period.tax_yoy,
      color: PALETTE.costNode,
      linkColor: PALETTE.costLink,
    });
  }
  if (period.interest != null && period.interest > 0) {
    finalOutflows.push({
      id: "interest",
      label: "利息支出",
      amount: period.interest,
      sub: fmtSub(period.interest_pct, period.interest_yoy), yoy: period.interest_yoy,
      color: PALETTE.costNode,
      linkColor: PALETTE.costLink,
    });
  }
  if (otherOut > 0) {
    finalOutflows.push({
      id: "other-out",
      label: "其他净支出",
      amount: otherOut,
      sub: `${(otherOut / rev * 100).toFixed(1)}%`,
      color: PALETTE.mutedNode,
      linkColor: PALETTE.mutedLink,
    });
  }

  const outSum = finalOutflows.reduce((acc, item) => acc + item.amount, 0);
  const netFromOp = Math.max(0, Math.min(opInc, netInc - otherIn));
  const opToNetH = opIncH * (netFromOp / Math.max(opInc, netFromOp + outSum, 1));
  const hasOpToNet = netFromOp > 0;
  const otherInTargetH = otherIn > 0
    ? (hasOpToNet ? Math.min(netH * 0.92, Math.max(0.4, netH * (otherIn / Math.max(netInc, 1)))) : netH)
    : 0;
  const opSub = fmtSub(period.operating_margin, period.operating_yoy, "营业利润率");
  const opLabelTop = opIncY + opIncH / 2 - labelHalfHeight("营业利润", opSub, 112, true);
  let netY = opIncY - 38;
  if (otherIn > 0) {
    const otherInH = Math.max(2.5, otherInTargetH);
    const otherInSub = fmtSub(otherIn / rev * 100, period.other_net_yoy);
    const otherInHalfH = labelHalfHeight("其他净收益", otherInSub, 120);
    // Lift netY so the other-in bar and its label stay cleanly above Operating profit's bar & backdrop.
    const maxOtherInY = Math.min(
      opIncY - otherInH - 28,
      opLabelTop - 8 - Math.max(otherInH, otherInH / 2 + otherInHalfH - 6),
    );
    netY = Math.min(netY, Math.floor(maxOtherInY));
  }

  const netSub = fmtSub(period.net_margin, period.net_income_yoy, "净利率");
  nodes.push({
    id: "net",
    label: "净利润",
    amount: netInc,
    sub: netSub, yoy: period.net_income_yoy,
    color: PALETTE.profitNode,
    x: xNet,
    y: netY,
    w: barW,
    h: netH,
    side: "right",
    maxLabelPx: rightLabelMax,
  });

  if (otherIn > 0) {
    const otherInH = Math.max(2.5, otherInTargetH);
    const otherInX = xOp - 68;
    const otherInY = netY;
    nodes.push({
      id: "other-in",
      label: "其他净收益",
      amount: otherIn,
      sub: fmtSub(otherIn / rev * 100, period.other_net_yoy), yoy: period.other_net_yoy,
      color: PALETTE.otherNode,
      x: otherInX,
      y: otherInY,
      w: barW,
      h: otherInH,
      side: "right",
      maxLabelPx: 120,
      labelYOffset: -6,
    });
    ribbons.push({
      from: "other-in",
      to: "net",
      x0: otherInX + barW,
      y0a: otherInY,
      y0b: otherInY + otherInH,
      x1: xNet,
      y1a: netY,
      y1b: netY + otherInTargetH,
      color: PALETTE.otherLink,
      label: `其他净收益 → 净利润 ${fmtFlowAmount(otherIn, currency)}`,
    });
  }

  if (hasOpToNet) {
    ribbons.push({
      from: "operating",
      to: "net",
      x0: xOp + barW,
      y0a: opIncY,
      y0b: opIncY + opToNetH,
      x1: xNet,
      y1a: netY + otherInTargetH,
      y1b: netY + netH,
      color: PALETTE.profitLink,
      label: `营业利润 → 净利润 ${fmtFlowAmount(netFromOp, currency)}`,
    });
  }

  let opCursor = opIncY + (hasOpToNet ? opToNetH : 0);
  const remainOpH = Math.max(0, opIncY + opIncH - opCursor);
  const netHalfH = labelHalfHeight("净利润", netSub, rightLabelMax);
  let rightBottom = nodeBottomExtent(netY, netH, netHalfH);
  let rightY = Math.max(netY + netH + 34, opIncY + opIncH + 4);

  for (const out of finalOutflows) {
    const h = visH(out.amount);
    const halfH = labelHalfHeight(out.label, out.sub, rightLabelMax);
    rightY = Math.max(rightY, minYForClearance(rightBottom, h, halfH, 12));
    const sliceH = outSum > 0 ? remainOpH * (out.amount / outSum) : 0;
    nodes.push({
      id: out.id,
      label: out.label,
      amount: out.amount,
      sub: out.sub, yoy: out.yoy,
      color: out.color,
      x: xNet,
      y: rightY,
      w: barW,
      h,
      side: "right",
      maxLabelPx: rightLabelMax,
    });
    if (sliceH > 0.15) {
      ribbons.push({
        from: "operating",
        to: out.id,
        x0: xOp + barW,
        y0a: opCursor,
        y0b: opCursor + sliceH,
        x1: xNet,
        y1a: rightY,
        y1b: rightY + h,
        color: out.linkColor,
        label: `${out.label} ${fmtFlowAmount(out.amount, currency)}`,
      });
    }
    opCursor += sliceH;
    rightBottom = nodeBottomExtent(rightY, h, halfH);
    rightY = rightBottom + 14;
  }

  ctx.bottomY = Math.max(ctx.bottomY, rightBottom + 14);
  return { opIncY, opIncH, opShareH, rightBottom };
}

/** Stage 4: Operating costs aggregate and itemized OpEx on the far-right column. */
function layoutOpexBranch(
  ctx: LayoutCtx,
  src: SpineSource,
  opexList: IncomeFlowOpex[],
  opexSum: number,
  opIncY: number,
  opIncH: number,
  opShareH: number,
  rightBottom: number,
): number {
  const { period, currency, barW, rev, xOp, xNet, rightLabelMax, visH, nodes, ribbons } = ctx;
  // Track bottom of right-side branches even when opexList is empty so Cost of revenue stays clear.
  let rightBranchBottom = Math.max(opIncY + opIncH, rightBottom);
  if (opexSum <= 0 || !opexList.length) return rightBranchBottom;

  const opexAggH = visH(opexSum);
  const aggId = "opex-total";
  const isSingleGenericOpex = opexList.length === 1 && opexList[0].key === "opex";
  const opSub = fmtSub(period.operating_margin, period.operating_yoy, "营业利润率");
  const opexSub = fmtSub(opexSum / rev * 100, period.operating_expense_yoy);
  const opBottom = nodeBottomExtent(opIncY, opIncH, labelHalfHeight("营业利润", opSub, 112, true));
  const opexOffset = isSingleGenericOpex ? 0 : -14;
  const opexHalfH = labelHalfHeight("营业费用", opexSub, 112, !isSingleGenericOpex);
  const opexAggY = Math.max(opIncY + opIncH + 44, minYForClearance(opBottom, opexAggH, opexHalfH, 8, opexOffset));

  nodes.push({
    id: aggId,
    label: "营业费用",
    amount: opexSum,
    sub: opexSub, yoy: period.operating_expense_yoy,
    color: PALETTE.costNode,
    x: xOp,
    y: opexAggY,
    w: barW,
    h: opexAggH,
    side: "right",
    maxLabelPx: 112,
    backdrop: !isSingleGenericOpex,
    labelYOffset: opexOffset,
  });

  // Keep source exit strictly inside [src.y, src.y + src.h] even under Chinese GAAP investment/other income.
  ribbons.push({
    from: src.id,
    to: aggId,
    x0: src.x,
    y0a: src.y + opShareH,
    y0b: src.y + src.h,
    x1: xOp,
    y1a: opexAggY,
    y1b: opexAggY + opexAggH,
    color: PALETTE.costLink,
    label: `营业费用合计 ${fmtFlowAmount(opexSum, currency)}`,
  });

  const opexAggExtent = nodeBottomExtent(opexAggY, opexAggH, opexHalfH, opexOffset);
  if (isSingleGenericOpex) {
    rightBranchBottom = Math.max(rightBranchBottom, opexAggExtent + 16);
    ctx.bottomY = Math.max(ctx.bottomY, rightBranchBottom);
    return rightBranchBottom;
  }

  let aggCursor = opexAggY;
  let prevRightBottom = rightBottom;
  for (const item of opexList) {
    const itemH = visH(item.amount);
    const itemSub = fmtSub(item.pct, item.yoy);
    const itemHalfH = labelHalfHeight(item.label, itemSub, rightLabelMax);
    const itemY = Math.max(opexAggY + 26, minYForClearance(prevRightBottom, itemH, itemHalfH, 12));
    const sliceH = opexAggH * (item.amount / opexSum);
    const id = `opex-${item.key}`;
    nodes.push({
      id,
      label: item.label,
      amount: item.amount,
      sub: itemSub, yoy: item.yoy,
      color: PALETTE.costNode,
      x: xNet,
      y: itemY,
      w: barW,
      h: itemH,
      side: "right",
      maxLabelPx: rightLabelMax,
    });
    ribbons.push({
      from: aggId,
      to: id,
      x0: xOp + barW,
      y0a: aggCursor,
      y0b: aggCursor + sliceH,
      x1: xNet,
      y1a: itemY,
      y1b: itemY + itemH,
      color: PALETTE.costLink,
      label: `${item.label} ${fmtFlowAmount(item.amount, currency)}`,
    });
    aggCursor += sliceH;
    prevRightBottom = nodeBottomExtent(itemY, itemH, itemHalfH);
    ctx.bottomY = Math.max(ctx.bottomY, prevRightBottom + 14);
  }
  return Math.max(rightBranchBottom, opexAggExtent + 18, prevRightBottom);
}

/** Stage 5: Cost of revenue placed cleanly below right-side expense/outflow branches. */
function layoutCostNode(ctx: LayoutCtx, src: SpineSource, rightBranchBottom: number): void {
  if (!src.pendingCost) return;
  const { period, currency, barW, revY, revH, xRev, xOp, nodes, ribbons } = ctx;
  const costX = xOp - 24;
  const costY = Math.max(revY + revH + 58, rightBranchBottom + 24);
  nodes.push({
    id: "cost",
    label: "营业成本",
    amount: src.pendingCost.amount,
    sub: fmtSub(period.cost_pct, period.cost_yoy), yoy: period.cost_yoy,
    color: PALETTE.costNode,
    x: costX,
    y: costY,
    w: barW,
    h: src.pendingCost.h,
    side: "right",
    maxLabelPx: 120,
  });
  ribbons.push({
    from: "revenue",
    to: "cost",
    x0: xRev + barW,
    y0a: src.revCostSplitY,
    y0b: revY + revH,
    x1: costX,
    y1a: costY,
    y1b: costY + src.pendingCost.h,
    color: PALETTE.costLink,
    label: `总营收 → 营业成本 ${fmtFlowAmount(src.pendingCost.amount, currency)}`,
  });
  ctx.bottomY = Math.max(ctx.bottomY, costY + src.pendingCost.h + 26);
}

/** Return true only when the period can reconcile all positive stages in the Sankey topology. */
export function canRenderSankey(period: IncomeFlowPeriod): boolean {
  if (!period.can_sankey) return false;
  const rev = period.revenue;
  const opInc = period.operating_income;
  const netInc = period.net_income;
  if (rev == null || rev <= 0 || opInc == null || opInc <= 0 || netInc == null || netInc <= 0) return false;
  const spineAmt = period.is_financial_like ? rev : period.gross_profit;
  if (spineAmt == null || spineAmt <= 0) return false;
  const opexSum = period.operating_expense
    ?? compressOpex(period.opex_items, rev).reduce((acc, item) => acc + item.amount, 0);
  if (opInc + opexSum > spineAmt + Math.max(1, rev * 0.005, spineAmt * 0.015)) return false;
  const taxIntOut = Math.max(0, period.tax ?? 0) + Math.max(0, period.interest ?? 0);
  if (taxIntOut > opInc + Math.max(1, opInc * 0.01)) return false;
  if (period.other_net != null && period.other_net > netInc + Math.max(1, netInc * 0.01)) return false;
  return true;
}

/** Pure geometry solver for the income statement Sankey diagram (exported for deterministic layout tests). */
export function layoutSankey(
  period: IncomeFlowPeriod,
  currency: string | null,
): SankeyLayout {
  const hasSegs = hasRenderableSegments(period);
  const hasSubSegs = hasSegs && period.segments.some(s => (s.children?.length ?? 0) >= 2);
  const width = 1020;
  const barW = 20;
  const MAX_H = 196;

  const rev = period.revenue!;
  const opInc = period.operating_income!;
  const netInc = period.net_income!;
  // Keep any non-operating adjustment that is material relative to profit (even if tiny vs revenue).
  const otherTol = Math.min(rev * 0.002, Math.max(Math.abs(opInc), Math.abs(netInc)) * 0.01);
  const otherIn = period.other_net != null && period.other_net > otherTol ? period.other_net : 0;
  const otherOut = period.other_net != null && period.other_net < -otherTol ? Math.abs(period.other_net) : 0;
  const scale = MAX_H / Math.max(rev, opInc + otherIn, netInc);
  const visH = (v: number) => Math.max(1.4, v * scale);

  const isFin = period.is_financial_like;
  const xSub = 132;
  const xSeg = hasSubSegs ? 286 : 208;
  const xRev = hasSubSegs ? 492 : hasSegs ? 434 : (isFin ? 160 : 156);
  const xGross = hasSubSegs ? 616 : hasSegs ? 576 : 386;
  const xOp = hasSubSegs ? 744 : hasSegs ? 724 : (isFin ? 512 : 624);
  const xNet = hasSubSegs ? 882 : hasSegs ? 876 : 870;
  const revY = 210;
  const revH = visH(rev);

  const ctx: LayoutCtx = {
    period,
    currency,
    width,
    barW,
    rev,
    revY,
    revH,
    hasSegs,
    hasSubSegs,
    xSub,
    xSeg,
    xRev,
    xGross,
    xOp,
    xNet,
    rightLabelMax: width - (xNet + barW + 14),
    visH,
    nodes: [
      {
        id: "revenue",
        label: "总营收",
        amount: rev,
        sub: fmtYoy(period.revenue_yoy),
        color: PALETTE.revNode,
        x: xRev,
        y: revY,
        w: barW,
        h: revH,
        side: "left",
        maxLabelPx: 120,
        backdrop: hasSegs,
      },
    ],
    ribbons: [],
    bottomY: revY + revH,
  };

  layoutSegments(ctx);
  const spineSrc = layoutGrossStage(ctx);
  const opexList = compressOpex(period.opex_items, period.revenue);
  const opexSum = opexList.reduce((acc, item) => acc + item.amount, 0);
  const { opIncY, opIncH, opShareH, rightBottom } = layoutOperatingAndNet(ctx, spineSrc, opexSum, otherIn, otherOut);
  const rightBranchBottom = layoutOpexBranch(ctx, spineSrc, opexList, opexSum, opIncY, opIncH, opShareH, rightBottom);
  layoutCostNode(ctx, spineSrc, rightBranchBottom);

  // Normalize vertical coordinates so headline sits comfortably above the top-most node/label
  const minY = Math.min(...ctx.nodes.map(n => n.y - 24));
  const shiftY = 76 - minY;
  for (const n of ctx.nodes) n.y += shiftY;
  for (const r of ctx.ribbons) {
    r.y0a += shiftY;
    r.y0b += shiftY;
    r.y1a += shiftY;
    r.y1b += shiftY;
  }

  const height = Math.ceil(Math.max(460, ctx.bottomY + shiftY + 24, ...ctx.nodes.map(n => n.y + Math.max(n.h, 36) + 34)));
  return { width, height, nodes: ctx.nodes, ribbons: ctx.ribbons };
}

function renderSankeySvg(
  symbol: string,
  period: IncomeFlowPeriod,
  currency: string | null,
  readout: HTMLElement,
): SVGSVGElement {
  const layout = layoutSankey(period, currency);
  const svg = svgEl("svg", {
    viewBox: `0 0 ${layout.width} ${layout.height}`,
    class: "sankey-svg",
    role: "group",
    "aria-label": `${symbol} ${period.label} 利润表`,
  });

  const headline = svgEl("text", { x: layout.width / 2, y: 40, "text-anchor": "middle", class: "sankey-headline" });
  headline.textContent = `${symbol} ${period.label} 利润表`;
  svg.append(headline);

  const ribbonsGroup = svgEl("g", { class: "sankey-links" });
  const ribbonEls: Array<{ el: SVGElement; from: string; to: string }> = [];
  for (const r of layout.ribbons) {
    const path = svgEl("path", {
      d: ribbonPath(r.x0, r.y0a, r.y0b, r.x1, r.y1a, r.y1b),
      fill: r.color,
      class: "sankey-link",
      "data-from": r.from,
      "data-to": r.to,
    });
    const title = svgEl("title");
    title.textContent = r.label;
    path.append(title);
    ribbonsGroup.append(path);
    ribbonEls.push({ el: path, from: r.from, to: r.to });
  }
  svg.append(ribbonsGroup);

  const nodesGroup = svgEl("g", { class: "sankey-nodes" });
  const hint = readout.textContent;
  const highlight = (nodeId: string | null, text = hint) => {
    readout.textContent = text;
    for (const item of ribbonEls) {
      const hit = nodeId != null && (item.from === nodeId || item.to === nodeId);
      item.el.classList.toggle("is-active", hit);
      item.el.classList.toggle("is-dim", nodeId != null && !hit);
    }
  };

  for (const n of layout.nodes) {
    const g = svgEl("g", { class: "sankey-node", "data-id": n.id, tabindex: 0 });
    const rect = svgEl("rect", {
      x: n.x,
      y: n.y,
      width: n.w,
      height: n.h,
      rx: 0,
      fill: n.color,
    });
    const title = svgEl("title");
    const detail = [n.label, fmtFlowAmount(n.amount, currency), n.sub, fmtYoy(n.yoy)].filter(Boolean);
    title.textContent = [...new Set(detail)].join(" · ");
    g.setAttribute("aria-label", title.textContent);
    g.append(title, rect);

    const nameLines = wrapLabel(n.label, n.maxLabelPx);
    const lines = [
      ...nameLines.map(text => ({ text, cls: "sankey-title" })),
      { text: fmtFlowAmount(n.amount, currency), cls: "sankey-val" },
      ...(n.sub ? [{ text: n.sub, cls: "sankey-meta" }] : []),
    ];
    const lineH = 15;
    const blockH = lines.length * lineH;
    const anchor = n.side === "left" ? "end" : "start";
    const tx = n.side === "left" ? n.x - 9 : n.x + n.w + 9;
    const topY = n.y + n.h / 2 - blockH / 2 + (n.labelYOffset ?? 0);
    const firstBaseline = topY + 11.5;

    if (n.backdrop) {
      const padX = 7;
      const padY = 4;
      const w = Math.max(...lines.map(l => textWidth(l.text))) + padX * 2;
      const bx = anchor === "end" ? tx - w + padX : tx - padX;
      g.append(svgEl("rect", {
        x: bx,
        y: topY - padY,
        width: w,
        height: blockH + padY * 2,
        rx: 4,
        class: "sankey-label-bg",
      }));
    }

    lines.forEach((l, idx) => {
      const t = svgEl("text", { x: tx, y: firstBaseline + idx * lineH, "text-anchor": anchor, class: l.cls });
      t.textContent = l.text;
      g.append(t);
    });

    g.addEventListener("focus", () => highlight(n.id, title.textContent));
    g.addEventListener("blur", () => highlight(null));
    g.addEventListener("mouseenter", () => highlight(n.id, title.textContent));
    g.addEventListener("mouseleave", () => highlight(null));
    nodesGroup.append(g);
  }
  svg.append(nodesGroup);
  return svg;
}

function renderBarRow(label: string, widthPct: number, color: string, valueText: string): HTMLDivElement {
  const row = el("div", "sankey-bar-row");
  row.append(el("span", "sankey-bar-label", label));
  const track = el("div", "sankey-bar-track");
  const fill = el("div", "sankey-bar-fill");
  fill.style.width = `${Math.max(2, widthPct)}%`;
  fill.style.background = color;
  track.append(fill);
  row.append(track, el("strong", "sankey-bar-num", valueText));
  return row;
}

function renderFallbackBars(period: IncomeFlowPeriod, currency: string | null): HTMLDivElement {
  const wrap = el("div", "sankey-fallback");
  if (period.non_sankey_reason) wrap.append(el("p", "fin-warning", period.non_sankey_reason));
  const rows: Array<{ label: string; amount: number | null; tone: string }> = [
    { label: "总营收", amount: period.revenue, tone: PALETTE.revNode },
    { label: "营业成本", amount: period.cost_of_revenue != null ? -period.cost_of_revenue : null, tone: PALETTE.costNode },
    { label: "毛利", amount: period.gross_profit, tone: (period.gross_profit ?? 0) >= 0 ? PALETTE.profitNode : PALETTE.costNode },
    ...period.opex_items.map(item => ({ label: item.label, amount: -item.amount, tone: PALETTE.costNode })),
    { label: "营业利润", amount: period.operating_income, tone: (period.operating_income ?? 0) >= 0 ? PALETTE.profitNode : PALETTE.costNode },
    { label: "净利润", amount: period.net_income, tone: (period.net_income ?? 0) >= 0 ? PALETTE.profitNode : PALETTE.costNode },
  ].filter(r => r.amount != null);

  const maxAbs = Math.max(1, ...rows.map(r => Math.abs(r.amount!)));
  for (const row of rows) {
    wrap.append(renderBarRow(row.label, (Math.abs(row.amount!) / maxAbs) * 100, row.tone, fmtFlowAmount(row.amount, currency)));
  }
  return wrap;
}

function incomeTable(p: IncomeFlowPeriod, currency: string | null) {
  const rows: string[][] = [];
  const add = (label: string, amount: number | null, yoy?: number | null) => {
    if (amount != null) rows.push([label, fixed(amount, 2), fmtPct(yoy)]);
  };
  add("总营收", p.revenue, p.revenue_yoy);
  add("营业成本", p.cost_of_revenue, p.cost_yoy);
  add("毛利", p.gross_profit, p.gross_yoy);
  add("营业费用", p.operating_expense, p.operating_expense_yoy);
  for (const item of p.opex_items) add("↳ " + item.label, item.amount, item.yoy);
  add("营业利润", p.operating_income, p.operating_yoy);
  add("利息费用", p.interest, p.interest_yoy);
  add("其他净额", p.other_net, p.other_net_yoy);
  add("所得税", p.tax, p.tax_yoy);
  add("净利润", p.net_income, p.net_income_yoy);
  return table(["利润表项目", "金额（" + (currency ?? "币种未知") + "）", "同比"], rows);
}

function renderSegments(period: IncomeFlowPeriod, currency: string | null): HTMLElement | null {
  if (!period.segments?.length) return null;
  const box = el("section", "sankey-segments");
  const head = el("div", "sankey-seg-head");
  head.append(el("strong", "", "主营构成参考"));
  if (period.segments_note) head.append(el("span", "fin-note", period.segments_note));
  box.append(head);
  // Scale bar widths by segment amount so segments with missing `pct` still render proportionally.
  const maxAmt = Math.max(1, ...period.segments.map(s => s.amount));
  for (const seg of period.segments) {
    const val = seg.pct != null
      ? `${fmtFlowAmount(seg.amount, currency)} (${seg.pct.toFixed(1)}%)`
      : fmtFlowAmount(seg.amount, currency);
    box.append(renderBarRow(seg.name, (seg.amount / maxAmt) * 100, PALETTE.revNode, val));
  }
  return box;
}

interface PeriodChoice {
  year: string;
  chipLabel: string;
  freq: "quarterly" | "annual";
  index: number;
  date: string;
}

function shortChipLabel(p: IncomeFlowPeriod, freq: "quarterly" | "annual"): string {
  if (freq === "annual") return "年报";
  const m = p.label.match(/Q([1-4])/i);
  if (m) return `Q${m[1]}`;
  if (p.label.includes("一")) return "Q1";
  if (p.label.includes("二")) return "Q2";
  if (p.label.includes("三")) return "Q3";
  if (p.label.includes("四")) return "Q4";
  const month = Number(p.date.slice(5, 7));
  return Number.isFinite(month) && month >= 1 ? `Q${Math.floor((month - 1) / 3) + 1}` : p.date.slice(5);
}

export function renderSankeyPanel(
  panel: HTMLElement,
  symbol: string,
  initial: IncomeFlowData,
  signal: AbortSignal,
  onAsk?: (prompt: string) => void,
) {
  const cache = new Map<"quarterly" | "annual", IncomeFlowData>([[initial.freq, initial]]);
  const otherFreq: "quarterly" | "annual" = initial.freq === "quarterly" ? "annual" : "quarterly";
  let currentFreq: "quarterly" | "annual" = initial.freq;
  let selectedIdx = 0;
  let siblingState: "loading" | "ready" | "failed" = "loading";

  const stage = el("div", "sankey-stage");
  const yearStrip = el("div", "sankey-years");
  const footBar = el("div", "sankey-foot-bar");
  panel.replaceChildren(yearStrip, stage, footBar);

  function buildYearGroups(): Map<string, PeriodChoice[]> {
    const groups = new Map<string, PeriodChoice[]>();
    const add = (freq: "quarterly" | "annual") => {
      const data = cache.get(freq);
      if (!data) return;
      data.periods.forEach((p, idx) => {
        const year = (p.date || "").slice(0, 4) || "其他";
        const list = groups.get(year) ?? [];
        list.push({ year, chipLabel: shortChipLabel(p, freq), freq, index: idx, date: p.date });
        groups.set(year, list);
      });
    };
    add("quarterly");
    add("annual");
    for (const list of groups.values()) {
      list.sort((a, b) => {
        if (a.freq !== b.freq) return a.freq === "quarterly" ? -1 : 1;
        return a.date.localeCompare(b.date);
      });
    }
    return new Map([...groups.entries()].sort((a, b) => b[0].localeCompare(a[0])));
  }

  function paintYearStrip() {
    const activeEl = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
    const focusedKey = activeEl && activeEl.className?.includes("sankey-chip") && activeEl.dataset?.chipKey
      ? activeEl.dataset.chipKey
      : null;

    yearStrip.replaceChildren();
    let restoreBtn: HTMLButtonElement | null = null;
    let activeBtn: HTMLButtonElement | null = null;
    const groups = buildYearGroups();
    for (const [year, items] of groups) {
      const card = el("div", "sankey-year-card");
      card.append(el("div", "sankey-year-title", year));
      const chips = el("div", "sankey-year-chips");
      for (const item of items) {
        const active = item.freq === currentFreq && item.index === selectedIdx;
        const key = `${item.freq}:${item.date}`;
        const btn = el("button", "sankey-chip", item.chipLabel);
        btn.type = "button";
        btn.dataset.chipKey = key;
        btn.setAttribute("aria-pressed", String(active));
        btn.onclick = () => {
          currentFreq = item.freq;
          selectedIdx = item.index;
          paint();
        };
        if (active) activeBtn = btn;
        if (focusedKey === key) restoreBtn = btn;
        chips.append(btn);
      }
      card.append(chips);
      yearStrip.append(card);
    }
    if (siblingState === "failed") {
      const retryCard = el("div", "sankey-year-card sankey-retry-card");
      retryCard.append(el("div", "sankey-year-title", otherFreq === "quarterly" ? "季报" : "年报"));
      const retryBtn = el("button", "sankey-chip", "重试加载");
      retryBtn.type = "button";
      retryBtn.dataset.chipKey = "retry";
      retryBtn.onclick = () => void prefetchSibling();
      if (focusedKey === "retry") restoreBtn = retryBtn;
      retryCard.append(retryBtn);
      yearStrip.append(retryCard);
    }
    if (focusedKey) (restoreBtn ?? activeBtn)?.focus?.();
  }

  function paint() {
    const data = cache.get(currentFreq);
    if (!data || !data.periods.length) {
      stage.replaceChildren(el("p", "fin-warning", "暂无可展示的利润表数据"));
      return;
    }
    if (selectedIdx >= data.periods.length) selectedIdx = 0;
    const period = data.periods[selectedIdx];
    const showSankey = canRenderSankey(period);

    stage.replaceChildren();
    if (showSankey) {
      const canvas = el("div", "sankey-canvas");
      const controls = el("div", "chart-legend");
      const readout = el("span", "chart-readout", "悬停节点查看同比 · 占比按总营收计算");
      controls.append(readout, chartTools(canvas, "利润表", () => incomeTable(period, data.currency)));
      canvas.append(controls, renderSankeySvg(symbol, period, data.currency, readout));
      stage.append(canvas);
    } else {
      const fallbackPeriod = period.non_sankey_reason
        ? period
        : { ...period, non_sankey_reason: "当期营业内或非经常性净收益结构无法按正向分流平衡，已切换为收支对照条形图" };
      const bars = renderFallbackBars(fallbackPeriod, data.currency);
      const controls = el("div", "chart-legend");
      controls.append(chartTools(bars, "收支对照", () => incomeTable(period, data.currency)));
      bars.append(controls);
      stage.append(bars);
    }

    const segsInSankey = showSankey && hasRenderableSegments(period);
    const segNode = segsInSankey ? null : renderSegments(period, data.currency);
    if (segNode) stage.append(segNode);
    if (period.segments?.length) {
      const detail = el("details", "income-detail");
      const rows: string[][] = [];
      for (const seg of period.segments) {
        for (const item of [seg, ...(seg.children ?? [])]) {
          rows.push([(item === seg ? "" : "↳ ") + item.name, fixed(item.amount, 2),
            item.pct == null ? "—" : fixed(item.pct, 2) + "%", fmtPct(item.yoy)]);
        }
      }
      detail.append(el("summary", "", "业务收入明细"), table(["收入项目", "金额（" + (data.currency ?? "币种未知") + "）", "占比", "同比"], rows));
      stage.append(detail);
    }

    paintYearStrip();

    footBar.replaceChildren();
    const sourceMeta = [
      data.source,
      data.currency,
      `报告期 ${period.date}`,
      segsInSankey && period.segments_note ? period.segments_note : null,
    ].filter(Boolean).join(" · ");
    footBar.append(el("span", "fin-note", sourceMeta));

    if (onAsk && period.revenue != null) {
      const askBtn = el("button", "sankey-primary-btn", "✦ 解读这份利润表");
      askBtn.type = "button";
      askBtn.onclick = () => {
        const summary = [
          `营收 ${fmtFlowAmount(period.revenue, data.currency)}${period.revenue_yoy != null ? `（${fmtYoy(period.revenue_yoy)}）` : ""}`,
          period.gross_margin != null ? `毛利率 ${period.gross_margin.toFixed(1)}%` : "",
          period.operating_margin != null ? `营业利润率 ${period.operating_margin.toFixed(1)}%` : "",
          period.net_income != null ? `净利润 ${fmtFlowAmount(period.net_income, data.currency)}（净利率 ${period.net_margin?.toFixed(1) ?? "—"}%）` : "",
        ].filter(Boolean).join("，");
        onAsk(`请结合 ${symbol} ${period.label}（${period.date}）利润表拆解（${summary}），分析营收驱动、费用率变化、盈利质量以及下一财季最值得跟踪的验证指标。`);
      };
      footBar.append(askBtn);
    }
    for (const warning of data.warnings) {
      footBar.append(el("p", "fin-warning", warning));
    }
  }

  async function prefetchSibling() {
    siblingState = "loading";
    paintYearStrip();
    try {
      const extra = await api<IncomeFlowData>(
        `./api/fundamentals?symbol=${encodeURIComponent(symbol)}&view=sankey&freq=${otherFreq}`,
        { signal },
      );
      if (signal.aborted) return;
      if (extra?.periods?.length) {
        cache.set(otherFreq, extra);
        siblingState = "ready";
      } else {
        siblingState = "failed";
      }
      // Update only the year strip so the user's active SVG and hover state stay intact
      paintYearStrip();
    } catch {
      if (signal.aborted) return;
      siblingState = "failed";
      paintYearStrip();
    }
  }

  paint();
  void prefetchSibling();
}
