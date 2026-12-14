// 真机调试时，apiBaseUrl 必须使用开发电脑的局域网 IP，不能使用 localhost。
// 电脑切换网络后，请同步更新为 ipconfig 中当前 WLAN 的 IPv4 地址。
module.exports = {
  apiBaseUrl: 'http://10.91.138.64:8000',
  requestTimeout: 10000,
  sessionKey: 'community_session_v1',
  registrationKey: 'community_registration_v1',
  defaultAvatarPath: '/assets/icons/default-avatar.png',
  maxNicknameLength: 16,
  maxPostContentLength: 1000,
  maxPostImages: 3,
  maxImageSizeBytes: 5 * 1024 * 1024,
  uploadTimeout: 30000
}
