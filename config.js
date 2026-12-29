// Configuration for Public Domain Score Collection
// Switch assetBaseUrl to your Backblaze B2 public bucket URL once uploaded,
// or pass ?assets=https://... in the URL query string to override dynamically.
window.ARCHIVE_CONFIG = {
  // Backblaze B2 public bucket URL (pass ?assets=/assets in URL to test local files instead)
  assetBaseUrl: "https://f001.backblazeb2.com/file/1930-pd-scores",
  localAssetBaseUrl: "/assets",
  dbUrlGz: "data/catalog.sqlite.gz?v=8",
  dbUrlRaw: "data/catalog.sqlite?v=8",
  playlistsUrl: "data/playlists.json?v=2",
  pageSize: 36,
};
