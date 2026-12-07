interface ExtractedTextNode {
  node_id: string;
  page_name: string;
  frame_name: string;
  layer_path: string;
  text: string;
  font_size: number | null;
  width: number | null;
  height: number | null;
}

interface FixInstruction {
  node_id: string;
  node_key?: string;
  new_text: string;
}

interface UndoEntry {
  node_id: string;
  node_key?: string;
  original_text: string;
  new_text: string;
}

const PURE_SYMBOL_OR_NUMBER_RE = /^[\d\s.,:%+\-/·•—–|()[\]#@!?]+$/;

let skipNumericOnly = true;

figma.showUI(__html__, { width: 440, height: 640, title: "Design Ops Copilot v2" });

function findTopFrameName(node: BaseNode): string {
  let current: BaseNode | null = node;
  let topFrame = "Canvas";
  while (current && current.type !== "PAGE" && current.type !== "DOCUMENT") {
    if (
      current.type === "FRAME" ||
      current.type === "COMPONENT" ||
      current.type === "COMPONENT_SET" ||
      current.type === "SECTION"
    ) {
      topFrame = current.name;
    }
    current = current.parent;
  }
  return topFrame;
}

function buildLayerPath(node: BaseNode): string {
  const parts: string[] = [];
  let current: BaseNode | null = node;
  while (current && current.type !== "PAGE" && current.type !== "DOCUMENT") {
    parts.unshift(current.name);
    current = current.parent;
  }
  return parts.join("/");
}

function collectTextNodes(roots: readonly SceneNode[], pageName: string): { nodes: ExtractedTextNode[]; skipped: number } {
  const results: ExtractedTextNode[] = [];
  const seen = new Set<string>();
  let skipped = 0;

  function visit(node: SceneNode): void {
    if ("visible" in node && !node.visible) {
      return;
    }
    if (node.type === "TEXT") {
      const text = node.characters.trim();
      if (text.length === 0 || seen.has(node.id)) {
        return;
      }
      if (skipNumericOnly && PURE_SYMBOL_OR_NUMBER_RE.test(text)) {
        skipped += 1;
        return;
      }
      seen.add(node.id);
      const fontSize = typeof node.fontSize === "number" ? node.fontSize : null;
      results.push({
        node_id: node.id,
        page_name: pageName,
        frame_name: findTopFrameName(node),
        layer_path: buildLayerPath(node),
        text,
        font_size: fontSize,
        width: Math.round(node.width),
        height: Math.round(node.height),
      });
      return;
    }
    if ("children" in node) {
      for (const child of node.children) {
        visit(child);
      }
    }
  }

  for (const root of roots) {
    visit(root);
  }
  return { nodes: results, skipped };
}

function scanAndSend(): void {
  const page = figma.currentPage;
  const selection = figma.currentPage.selection;
  const scope = selection.length > 0 ? selection : page.children;
  const scopeLabel = selection.length > 0 ? `已选 ${selection.length} 个图层` : `当前整页 (${page.name})`;
  const { nodes, skipped } = collectTextNodes(scope, page.name);
  figma.ui.postMessage({
    type: "scan-result",
    payload: {
      project_name: `${figma.root.name} - ${page.name}`,
      scope_label: scopeLabel,
      skipped_noise: skipped,
      nodes,
    },
  });
}

async function loadFontsForTextNode(node: TextNode): Promise<void> {
  const len = node.characters.length;
  const fonts: FontName[] =
    len > 0
      ? node.getRangeAllFontNames(0, len)
      : [node.fontName === figma.mixed ? { family: "Inter", style: "Regular" } : node.fontName];
  const uniqueMap = new Map<string, FontName>();
  for (const f of fonts) {
    uniqueMap.set(`${f.family}::${f.style}`, f);
  }
  await Promise.all(Array.from(uniqueMap.values()).map((f) => figma.loadFontAsync(f)));
}

function findOwningPage(node: BaseNode): PageNode | null {
  let cur: BaseNode | null = node.parent;
  while (cur) {
    if (cur.type === "PAGE") return cur;
    cur = cur.parent;
  }
  return null;
}

async function focusNodeById(nodeId: string): Promise<void> {
  const node = await figma.getNodeByIdAsync(nodeId);
  if (!node || node.type === "DOCUMENT" || node.type === "PAGE") {
    figma.ui.postMessage({
      type: "focus-result",
      payload: { ok: false, node_id: nodeId, message: `未找到节点 #${nodeId}` },
    });
    return;
  }
  const page = findOwningPage(node);
  if (page && page.id !== figma.currentPage.id) {
    await figma.setCurrentPageAsync(page);
  }
  const sceneNode = node as SceneNode;
  figma.currentPage.selection = [sceneNode];
  figma.viewport.scrollAndZoomIntoView([sceneNode]);
  figma.ui.postMessage({
    type: "focus-result",
    payload: { ok: true, node_id: nodeId, message: `已定位并选中图层 #${nodeId}` },
  });
}

async function applyFixesToCanvas(fixes: FixInstruction[]): Promise<void> {
  const undoEntries: UndoEntry[] = [];
  const appliedNodeKeys: string[] = [];
  const failed: Array<{ node_id: string; reason: string }> = [];

  for (const fix of fixes) {
    try {
      const node = await figma.getNodeByIdAsync(fix.node_id);
      if (!node || node.type !== "TEXT") {
        failed.push({ node_id: fix.node_id, reason: "节点不存在或不是文本图层" });
        continue;
      }
      const prevText = node.characters;
      if (prevText === fix.new_text) {
        if (fix.node_key) appliedNodeKeys.push(fix.node_key);
        continue;
      }
      await loadFontsForTextNode(node);
      node.characters = fix.new_text;
      undoEntries.push({
        node_id: fix.node_id,
        node_key: fix.node_key,
        original_text: prevText,
        new_text: fix.new_text,
      });
      if (fix.node_key) appliedNodeKeys.push(fix.node_key);
    } catch (err) {
      failed.push({
        node_id: fix.node_id,
        reason: err instanceof Error ? err.message : String(err),
      });
    }
  }

  figma.ui.postMessage({
    type: "apply-result",
    payload: {
      applied_count: undoEntries.length,
      failed,
      applied_node_keys: appliedNodeKeys,
      undo_entries: undoEntries,
    },
  });
  scanAndSend();
}

async function undoCanvasFixes(entries: UndoEntry[]): Promise<void> {
  let restored = 0;
  const failed: Array<{ node_id: string; reason: string }> = [];
  for (const entry of entries) {
    try {
      const node = await figma.getNodeByIdAsync(entry.node_id);
      if (!node || node.type !== "TEXT") {
        failed.push({ node_id: entry.node_id, reason: "节点不存在" });
        continue;
      }
      await loadFontsForTextNode(node);
      node.characters = entry.original_text;
      restored += 1;
    } catch (err) {
      failed.push({
        node_id: entry.node_id,
        reason: err instanceof Error ? err.message : String(err),
      });
    }
  }
  figma.ui.postMessage({
    type: "undo-result",
    payload: { restored_count: restored, failed },
  });
  scanAndSend();
}

figma.ui.onmessage = async (msg: {
  type: string;
  skip_numeric?: boolean;
  node_id?: string;
  fixes?: FixInstruction[];
  entries?: UndoEntry[];
}) => {
  if (msg.type === "rescan") {
    if (typeof msg.skip_numeric === "boolean") {
      skipNumericOnly = msg.skip_numeric;
    }
    scanAndSend();
  } else if (msg.type === "focus-node" && msg.node_id) {
    await focusNodeById(msg.node_id);
  } else if (msg.type === "apply-fixes" && Array.isArray(msg.fixes)) {
    await applyFixesToCanvas(msg.fixes);
  } else if (msg.type === "undo-fixes" && Array.isArray(msg.entries)) {
    await undoCanvasFixes(msg.entries);
  } else if (msg.type === "close") {
    figma.closePlugin();
  }
};

scanAndSend();
