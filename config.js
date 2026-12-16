// 真机调试时，apiBaseUrl 必须使用开发电脑的局域网 IP，不能使用 localhost。
// 开发电脑 IP 或端口变化时，请手动更新 apiBaseUrl。
module.exports = {
  apiBaseUrl: 'http://10.18.63.223:8000',
  requestTimeout: 10000,
  sessionKey: 'community_session_v1',
  registrationKey: 'community_registration_v1',
  defaultAvatarPath: '/assets/icons/default-avatar.png',
  maxNicknameLength: 16,
  maxPostContentLength: 1000,
  maxPostImages: 3,
  maxCommentLength: 500,
  maxImageSizeBytes: 5 * 1024 * 1024,
  uploadTimeout: 30000
}
