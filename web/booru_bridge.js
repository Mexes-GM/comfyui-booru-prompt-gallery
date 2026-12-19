// Adds "Use in Booru Prompt Gallery" to ComfyUI's File menu and to the top action bar, and
// keeps a workflow published that way up to date when it is saved, renamed or edited.
// The workflow actions menu (workflow name, top left) is built inside the frontend and has no extension hook.
// The graph is converted with ComfyUI's own app.graphToPrompt(); never convert by hand.
//
// Saves are noticed through the workflow store (a Pinia store): $onAction is Pinia's public
// way to observe actions, so nothing in ComfyUI is patched. A record is linked to the
// workflow file it was published from by its path, which the bridge stores.
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const COMMAND_ID = "BooruPromptGallery.Publish";
const SETTING_AUTO = "BooruPromptGallery.Sync.OnSave";
const SETTING_LIVE = "BooruPromptGallery.Sync.OnChange";
const LIVE_DELAY_MS = 2000;

function notify(severity, summary, detail, life) {
  const toast = app.extensionManager?.toast;
  if (toast?.add) {
    toast.add({ severity, summary, detail, life: life ?? (severity === "success" ? 4000 : 8000) });
  } else if (severity === "error") {
    alert(detail ? `${summary}\n${detail}` : summary);
  }
}

function setting(id, fallback) {
  try {
    const value = app.extensionManager?.setting?.get?.(id) ?? app.ui?.settings?.getSettingValue?.(id);
    return value === undefined || value === null ? fallback : value;
  } catch {
    return fallback;
  }
}

function workflowStore() {
  return app.extensionManager?.workflow ?? null;
}

// graphToPrompt() keeps every node, not only those that lead to an output, so ask the
// server which classes are output nodes. If a lookup fails, do not block publishing.
async function hasOutputNode(prompt) {
  const classes = [...new Set(Object.values(prompt).map((n) => n.class_type))];
  const flags = await Promise.all(
    classes.map(async (cls) => {
      try {
        const res = await api.fetchApi(`/object_info/${encodeURIComponent(cls)}`);
        if (!res.ok) return true;
        return Boolean((await res.json())?.[cls]?.output_node);
      } catch {
        return true;
      }
    })
  );
  return flags.some(Boolean);
}

function nameOf(workflow) {
  // The tab's file name; unsaved workflows still have a temporary name.
  const name = String(workflow?.filename ?? "").replace(/\.json$/i, "").trim().slice(0, 120);
  return name || "Untitled workflow";
}

async function errorText(res) {
  try {
    const body = await res.json();
    if (body?.error) return String(body.error);
  } catch {
    // Not JSON: keep the status.
  }
  return `HTTP ${res.status}`;
}

async function post(body) {
  const res = await api.fetchApi("/booru_bridge/workflows", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await errorText(res));
  return res.json();
}

/** Published records with the ComfyUI file each came from (only this page gets the paths). */
async function links() {
  const res = await api.fetchApi("/booru_bridge/workflows");
  if (!res.ok) throw new Error(await errorText(res));
  return (await res.json())?.workflows ?? [];
}

async function linkFor(path) {
  if (!path) return null;
  return (await links()).find((w) => w.path === path) ?? null;
}

/** The active graph in API format, or null when it has no output node (already reported). */
async function currentGraph() {
  const { workflow, output } = await app.graphToPrompt();
  if (!output || Object.keys(output).length === 0 || !(await hasOutputNode(output))) return null;
  return { ui: workflow, api: output };
}

async function publish() {
  try {
    const active = workflowStore()?.activeWorkflow;
    const graph = await currentGraph();
    if (!graph) {
      notify("error", "This workflow has no output node", "Add a node that saves or previews an image, then try again.");
      return;
    }
    const name = nameOf(active);
    const path = active?.path ?? null;
    let linked = null;
    try {
      linked = await linkFor(path);
    } catch {
      // Publish anyway; the id then comes from the name, as before.
    }
    await post({ name, path, ...(linked ? { id: linked.id } : {}), ...graph });
    const followUp = setting(SETTING_AUTO, true) && active && !active.isTemporary
      ? " Saving it in ComfyUI updates it there too."
      : "";
    notify("success", "Ready in Booru Prompt Gallery", `"${name}" can now be picked in the gallery's ComfyUI panel.${followUp}`);
  } catch (err) {
    notify("error", "Could not add the workflow", err?.message ?? String(err));
  }
}

// --- Keeping linked workflows up to date ------------------------------------------------

let syncing = Promise.resolve();

/** Runs one sync after another, so a save and a change never race. */
function queue(task) {
  syncing = syncing.then(task, task);
  return syncing;
}

/** Republishes the active workflow when it is linked. Quiet when nothing changed. */
function republish(workflow, { announce }) {
  return queue(async () => {
    const store = workflowStore();
    if (!workflow || store?.activeWorkflow !== workflow) return; // only the open graph can be converted
    let linked;
    try {
      linked = await linkFor(workflow.path);
    } catch {
      return;
    }
    if (!linked) return;
    try {
      const graph = await currentGraph();
      if (!graph) return;
      const saved = await post({ id: linked.id, name: nameOf(workflow), path: workflow.path, ...graph });
      if (saved?.changed && announce) {
        notify("success", "Updated in Booru Prompt Gallery", `"${saved.name}" now sends the saved version.`, 2500);
      }
    } catch (err) {
      notify("error", "Could not update the workflow in Booru Prompt Gallery", err?.message ?? String(err));
    }
  });
}

/** A linked file got a new path: the record keeps its id and follows the file. */
function relink(oldPath, workflow) {
  return queue(async () => {
    if (!oldPath || !workflow?.path || oldPath === workflow.path) return;
    let linked;
    try {
      linked = await linkFor(oldPath);
    } catch {
      return;
    }
    if (!linked) return;
    const isOpen = workflowStore()?.activeWorkflow === workflow;
    try {
      const graph = isOpen ? await currentGraph() : null;
      await post({ id: linked.id, name: nameOf(workflow), path: workflow.path, ...(graph ?? {}) });
    } catch (err) {
      notify("error", "Could not update the workflow in Booru Prompt Gallery", err?.message ?? String(err));
    }
  });
}

function watchStore() {
  const store = workflowStore();
  if (typeof store?.$onAction !== "function") {
    console.warn("[Booru Prompt Gallery] This ComfyUI has no workflow store to watch; saved workflows are not sent to the gallery on their own.");
    return;
  }
  store.$onAction(({ name, args, after }) => {
    const workflow = args?.[0];
    if (name === "saveWorkflow") {
      after(() => {
        if (setting(SETTING_AUTO, true)) void republish(workflow, { announce: true });
      });
    } else if (name === "renameWorkflow") {
      const oldPath = workflow?.path;
      after((result) => {
        if (result !== false) void relink(oldPath, workflow);
      });
    } else if (name === "saveAs") {
      // Saving an unsaved tab moves it to a real file; a copy of a saved file starts unlinked.
      const oldPath = workflow?.path;
      const wasTemporary = Boolean(workflow?.isTemporary);
      after((created) => {
        if (wasTemporary && created) void relink(oldPath, created);
      });
    }
  });
}

function watchChanges() {
  let timer = null;
  api.addEventListener("graphChanged", () => {
    if (!setting(SETTING_LIVE, false)) return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      const workflow = workflowStore()?.activeWorkflow;
      if (workflow && !workflow.isTemporary) void republish(workflow, { announce: false });
    }, LIVE_DELAY_MS);
  });
}

app.registerExtension({
  name: "BooruPromptGallery.Bridge",
  commands: [{ id: COMMAND_ID, label: "Use in Booru Prompt Gallery", icon: "pi pi-send", function: publish }],
  menuCommands: [{ path: ["File"], commands: [COMMAND_ID] }],
  actionBarButtons: [
    { icon: "pi pi-send", label: "Use in Booru Prompt Gallery", tooltip: "Use this workflow in Booru Prompt Gallery", onClick: publish },
  ],
  settings: [
    {
      id: SETTING_AUTO,
      category: ["Booru Prompt Gallery", "Sync", "On save"],
      name: "Update the gallery's copy when you save",
      tooltip: "A workflow you added with Use in Booru Prompt Gallery is sent again each time you save it.",
      type: "boolean",
      defaultValue: true,
    },
    {
      id: SETTING_LIVE,
      category: ["Booru Prompt Gallery", "Sync", "On change"],
      name: "Also update it while you edit, before saving",
      tooltip: "Sends the open workflow 2 seconds after each change. Only for workflows you added.",
      type: "boolean",
      defaultValue: false,
    },
  ],
  setup() {
    watchStore();
    watchChanges();
  },
});
