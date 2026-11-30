"use client";

import { useState, type FormEvent } from "react";
import { API_BASE_URL, apiFetch } from "@/lib/api";

export default function ReferenceImportDialog({ selectedClub, onClose, onImported, localImportAllowed }: {
  selectedClub: string;
  onClose: () => void;
  onImported: () => Promise<void>;
  localImportAllowed: boolean;
}) {
  const [importMode, setImportMode] = useState<"path" | "file">("file");
  const [importFilePath, setImportFilePath] = useState<string>("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [importTitle, setImportTitle] = useState<string>("");
  const [importAuthor, setImportAuthor] = useState<string>("社群使用者");
  const [importLicense, setImportLicense] = useState<string>("個人學習參考");
  const [importSourceUrl, setImportSourceUrl] = useState<string>("");
  const [importing, setImporting] = useState<boolean>(false);
  const [importError, setImportError] = useState<string | null>(null);

  const handleImportSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setImporting(true);
    setImportError(null);

    try {
      if (importMode === "file" && uploadFile) {
        const formData = new FormData();
        formData.append("file", uploadFile);
        formData.append("club_type", selectedClub);
        formData.append("handedness", "right");
        formData.append("camera_angle", "DTL");
        formData.append("title", importTitle || `標準 ${selectedClub} 示範揮桿`);
        formData.append("reference_author", importAuthor);
        formData.append("content_license", importLicense);
        formData.append("source_url", importSourceUrl);
        formData.append("is_default", "true");

        const res = await fetch(`${API_BASE_URL}/api/reference-swings/upload`, {
          method: "POST",
          body: formData,
        });

        if (!res.ok) {
          const errData = await res.json().catch(() => ({}));
          throw new Error(errData.detail || `上傳失敗 (${res.status})`);
        }
      } else {
        if (!importFilePath) throw new Error("請輸入合法的本機影片檔案路徑");
        await apiFetch("/api/reference-swings/import-local", {
          method: "POST",
          body: JSON.stringify({
            file_path: importFilePath,
            club_type: selectedClub,
            handedness: "right",
            camera_angle: "DTL",
            shot_type: "full_swing",
            title: importTitle || `標準 ${selectedClub} 示範揮桿`,
            reference_author: importAuthor,
            content_license: importLicense,
            source_url: importSourceUrl,
            is_default: true,
          }),
        });
      }

      onClose();
      setUploadFile(null);
      setImportFilePath("");
      await onImported();
    } catch (err: any) {
      setImportError(err.message || "匯入示範影片失敗");
    } finally {
      setImporting(false);
    }
  };

  return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-4 animate-fadeIn">
          <div className="w-full max-w-md rounded-2xl border border-sky-800/80 bg-gradient-to-b from-[#0b1724] to-[#070e17] p-5 shadow-2xl space-y-4">
            <div className="flex items-center justify-between border-b border-gray-800 pb-3">
              <h3 className="font-bold text-white text-sm">
                匯入 {selectedClub} 示範揮桿影片
              </h3>
              <button
                type="button"
                onClick={() => onClose()}
                className="text-gray-400 hover:text-white"
              >
                ✕
              </button>
            </div>

            {/* 匯入方式 Toggle */}
            <div className="flex rounded-lg border border-gray-800 bg-black/40 p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setImportMode("file")}
                className={`flex-1 py-1 rounded text-center transition ${
                  importMode === "file" ? "bg-cyan-600 text-white font-bold" : "text-gray-400"
                }`}
              >
                選擇影片檔案直傳
              </button>
              {localImportAllowed && <button
                type="button"
                onClick={() => setImportMode("path")}
                className={`flex-1 py-1 rounded text-center transition ${
                  importMode === "path" ? "bg-cyan-600 text-white font-bold" : "text-gray-400"
                }`}
              >
                本機安全目錄路徑
              </button>}
            </div>

            {importError && (
              <div className="rounded-lg bg-red-950/80 border border-red-800 p-2.5 text-xs text-red-200">
                {importError}
              </div>
            )}

            <form onSubmit={handleImportSubmit} className="space-y-3 text-xs">
              {importMode === "file" ? (
                <div>
                  <label className="block text-gray-300 mb-1">
                    選擇影片檔案 (*.mp4 / *.mov，上限 500MB) <span className="text-red-400">*</span>
                  </label>
                  <input
                    type="file"
                    accept="video/mp4,video/quicktime,video/x-m4v"
                    onChange={(e) => setUploadFile(e.target.files?.[0] || null)}
                    className="w-full rounded-lg border border-gray-700 bg-black/50 px-3 py-2 text-white file:mr-3 file:py-1 file:px-2.5 file:rounded file:border-0 file:text-xs file:font-semibold file:bg-cyan-900 file:text-cyan-200 hover:file:bg-cyan-800"
                    required
                  />
                </div>
              ) : (
                <div>
                  <label className="block text-gray-300 mb-1">
                    本機白名單路徑 (assets/ / storage_data/ 等) <span className="text-red-400">*</span>
                  </label>
                  <input
                    type="text"
                    placeholder="assets/reference_videos/my_swing.mp4"
                    value={importFilePath}
                    onChange={(e) => setImportFilePath(e.target.value)}
                    className="w-full rounded-lg border border-gray-700 bg-black/50 px-3 py-2 text-white placeholder-gray-600"
                    required
                  />
                </div>
              )}

              <div>
                <label className="block text-gray-300 mb-1">
                  示範影片標題 <span className="text-red-400">*</span>
                </label>
                <input
                  type="text"
                  placeholder={`標準 ${selectedClub} DTL 示範揮桿`}
                  value={importTitle}
                  onChange={(e) => setImportTitle(e.target.value)}
                  className="w-full rounded-lg border border-gray-700 bg-black/50 px-3 py-2 text-white"
                  required
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-gray-300 mb-1">示範選手 / 教練</label>
                  <input
                    type="text"
                    value={importAuthor}
                    onChange={(e) => setImportAuthor(e.target.value)}
                    className="w-full rounded-lg border border-gray-700 bg-black/50 px-3 py-2 text-white"
                  />
                </div>
                <div>
                  <label className="block text-gray-300 mb-1">授權模式說明</label>
                  <input
                    type="text"
                    value={importLicense}
                    onChange={(e) => setImportLicense(e.target.value)}
                    className="w-full rounded-lg border border-gray-700 bg-black/50 px-3 py-2 text-white"
                  />
                </div>
              </div>

              <div>
                <label className="block text-gray-300 mb-1">原始出處或連結 (選填)</label>
                <input
                  type="text"
                  placeholder="https://..."
                  value={importSourceUrl}
                  onChange={(e) => setImportSourceUrl(e.target.value)}
                  className="w-full rounded-lg border border-gray-700 bg-black/50 px-3 py-2 text-white"
                />
              </div>

              <div className="p-2 rounded bg-amber-950/40 border border-amber-900/40 text-[11px] text-amber-200">
                ℹ️ 匯入後影片狀態將設為「待校準 (needs_calibration)」，未經人工校正前不會生成捏造的時間碼。
              </div>

              <div className="pt-2 flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={() => onClose()}
                  className="rounded-lg border border-gray-700 px-4 py-2 text-gray-300 hover:border-gray-500"
                >
                  取消
                </button>
                <button
                  type="submit"
                  disabled={importing}
                  className="rounded-lg bg-emerald-600 px-5 py-2 font-bold text-white hover:bg-emerald-500 disabled:opacity-50"
                >
                  {importing ? "上傳並分析中..." : "確認匯入"}
                </button>
              </div>
            </form>
          </div>
        </div>
  );
}
