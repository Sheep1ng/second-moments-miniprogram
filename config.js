// 真机调试时，apiBaseUrl 必须使用开发电脑的局域网 IP，不能使用 localhost。
// 启动本地后端时会自动检测当前局域网 IPv4 并更新这里；也可手动运行 backend/app/dev_sync.py。
module.exports = {
  apiBaseUrl: 'http://10.119.7.64:8000',
  requestTimeout: 10000,
  sessionKey: 'community_session_v1',
  registrationKey: 'community_registration_v1',
  defaultAvatarPath: '/assets/icons/default-avatar.png',
  maxNicknameLength: 16,
  maxPostContentLength: 1000,
  maxPostImages: 9,
  maxCommentLength: 500,
  maxImageSizeBytes: 10 * 1024 * 1024,
  uploadTimeout: 60000
}
