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

figma.showUI(__html__, { width: 400, height: 520, title: "Design Ops Copilot" });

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

function collectTextNodes(roots: readonly SceneNode[], pageName: string): ExtractedTextNode[] {
  const results: ExtractedTextNode[] = [];
  const seen = new Set<string>();

  function visit(node: SceneNode): void {
    if ("visible" in node && !node.visible) {
      return;
    }
    if (node.type === "TEXT") {
      const text = node.characters.trim();
      if (text.length > 0 && !seen.has(node.id)) {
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
      }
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
  return results;
}

function scanAndSend(): void {
  const page = figma.currentPage;
  const selection = figma.currentPage.selection;
  const scope = selection.length > 0 ? selection : page.children;
  const scopeLabel = selection.length > 0 ? `已选 ${selection.length} 个图层` : `当前整页 (${page.name})`;
  const nodes = collectTextNodes(scope, page.name);
  figma.ui.postMessage({
    type: "scan-result",
    payload: {
      project_name: `${figma.root.name} - ${page.name}`,
      scope_label: scopeLabel,
      nodes,
    },
  });
}

figma.ui.onmessage = (msg: { type: string }) => {
  if (msg.type === "rescan") {
    scanAndSend();
  } else if (msg.type === "close") {
    figma.closePlugin();
  }
};

scanAndSend();
