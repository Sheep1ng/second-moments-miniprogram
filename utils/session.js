const config = require('../config')

function syncGlobalUser(user) {
  try {
    const app = getApp()
    if (app && app.globalData) {
      app.globalData.userInfo = user || null
    }
  } catch (error) {
    // getApp may be unavailable while modules are unit tested outside the mini program.
  }
}

function getSession() {
  const stored = wx.getStorageSync(config.sessionKey)
  if (!stored || typeof stored !== 'object' || !stored.token || !stored.user) {
    return null
  }

  return {
    token: stored.token,
    user: stored.user
  }
}

function saveSession({ token, user }) {
  if (!token || !user) {
    throw new Error('保存会话时缺少 Token 或用户信息')
  }

  const session = { token, user }
  wx.setStorageSync(config.sessionKey, session)
  clearRegistration()
  syncGlobalUser(user)
  return session
}

function getToken() {
  const session = getSession()
  return session ? session.token : ''
}

function getUserSummary() {
  const session = getSession()
  return session ? session.user : null
}

function updateUserSummary(user) {
  const session = getSession()
  if (!session || !user) {
    return null
  }

  return saveSession({
    token: session.token,
    user
  })
}

function clearSession() {
  wx.removeStorageSync(config.sessionKey)
  clearRegistration()
  syncGlobalUser(null)
}

function saveRegistration(registration) {
  if (!registration || !registration.registrationToken) {
    throw new Error('保存注册信息时缺少 registrationToken')
  }

  const pendingRegistration = {
    registrationToken: registration.registrationToken,
    phoneMasked: registration.phoneMasked || '',
    registrationExpiresAt: registration.registrationExpiresAt || 0
  }
  wx.setStorageSync(config.registrationKey, pendingRegistration)
  return pendingRegistration
}

function getRegistration() {
  const stored = wx.getStorageSync(config.registrationKey)
  if (
    !stored ||
    typeof stored !== 'object' ||
    !stored.registrationToken
  ) {
    return null
  }

  return stored
}

function clearRegistration() {
  wx.removeStorageSync(config.registrationKey)
}

module.exports = {
  getSession,
  saveSession,
  getToken,
  getUserSummary,
  updateUserSummary,
  clearSession,
  saveRegistration,
  getRegistration,
  clearRegistration
}
