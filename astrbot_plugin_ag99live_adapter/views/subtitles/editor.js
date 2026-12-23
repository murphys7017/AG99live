"use strict";
(() => {
  const css = document.getElementById("css");
  const save = document.getElementById("save");
  const result = document.getElementById("result");
  const preview = document.getElementById("preview");
  const url = document.getElementById("obs-url");
  const saveSettings = document.getElementById("save-settings");
  const settingKeys = [
    "subtitle-font-size", "subtitle-width", "subtitle-height",
    "reading-font-size", "reading-width", "reading-height",
  ];
  const settingNames = Object.fromEntries(settingKeys.map((key) => [key, key.replaceAll("-", "_")]));
  url.value = `${location.origin}/subtitle/`;
  const example = ":root {\n  --subtitle-font-size: clamp(26px, 5.3vw, 64px);\n  --subtitle-card-background: #2c2345;\n  --subtitle-color: #faf8ff;\n}\n";
  let saved = "";
  let savedSettings = {};
  function showDraft() { preview.contentWindow?.postMessage({ type: "subtitle.css-preview", css: css.value }, location.origin); }
  function readSettings() {
    return Object.fromEntries(settingKeys.map((id) => [
      settingNames[id],
      Number(document.getElementById(id).value),
    ]));
  }
  function showSettingsDraft() {
    preview.contentWindow?.postMessage({
      type: "subtitle.settings-preview",
      settings: readSettings(),
    }, location.origin);
  }
  css.addEventListener("input", () => { result.textContent = "预览已更新，尚未保存"; showDraft(); });
  for (const id of settingKeys) {
    document.getElementById(id).addEventListener("input", () => {
      result.textContent = "尺寸预览已更新，尚未保存";
      showSettingsDraft();
    });
  }
  preview.addEventListener("load", () => { showDraft(); showSettingsDraft(); });
  document.getElementById("example").onclick = () => { css.value += `\n${example}`; css.dispatchEvent(new Event("input")); };
  document.getElementById("reset").onclick = () => { css.value = ""; css.dispatchEvent(new Event("input")); result.textContent = "已预览默认样式，点击保存后应用"; };
  save.onclick = async () => {
    const submitted = css.value;
    save.disabled = true;
    result.textContent = "正在保存…";
    try {
      const response = await fetch("/subtitle/custom.css", { method: "PUT", headers: { "Content-Type": "text/css; charset=utf-8" }, body: submitted });
      if (!response.ok) throw new Error(`保存失败（${response.status}）`);
      saved = submitted;
      result.textContent = css.value === saved ? "已保存，OBS 字幕样式已更新" : "已保存上一版，当前还有未保存的修改";
    } catch (error) { result.textContent = error.message; }
    finally { save.disabled = false; }
  };
  saveSettings.onclick = async () => {
    const submitted = readSettings();
    saveSettings.disabled = true;
    result.textContent = "正在保存尺寸…";
    try {
      const response = await fetch("/subtitle/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(submitted),
      });
      if (!response.ok) throw new Error(`尺寸保存失败（${response.status}）`);
      savedSettings = submitted;
      result.textContent = "已保存，普通字幕和共读字幕已更新";
    } catch (error) { result.textContent = error.message; }
    finally { saveSettings.disabled = false; }
  };
  document.getElementById("copy").onclick = async () => {
    try { await navigator.clipboard.writeText(url.value); result.textContent = "已复制字幕地址"; }
    catch { url.focus(); url.select(); result.textContent = "请复制选中的地址"; }
  };
  fetch("/subtitle/config").then(async (response) => {
    if (!response.ok) throw new Error("无法加载字幕配置，请刷新重试");
    const config = await response.json();
    css.value = saved = config.css;
    const settings = config.settings || {};
    for (const id of settingKeys) {
      const value = settings[settingNames[id]];
      if (Number.isFinite(Number(value))) document.getElementById(id).value = value;
    }
    savedSettings = readSettings();
    document.getElementById("css-path").textContent = config.css_path;
    css.disabled = save.disabled = saveSettings.disabled = false;
    result.textContent = "已加载当前样式";
    showDraft();
    showSettingsDraft();
  }).catch((error) => { result.textContent = error.message; });
  window.addEventListener("beforeunload", (event) => {
    if (css.value !== saved || JSON.stringify(readSettings()) !== JSON.stringify(savedSettings)) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
})();
