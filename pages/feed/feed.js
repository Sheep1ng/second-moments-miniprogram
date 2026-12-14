const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')

Page({
  data: {
    pageTitle: '首页信息流',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    defaultAvatar: config.defaultAvatarPath
  },

  onLoad() {
    this.verifySession()
  },

  async verifySession() {
    if (!session.getToken()) {
      wx.showToast({ title: '请先登录', icon: 'none' })
      wx.reLaunch({ url: '/pages/login/login' })
      return
    }

    this.setData({
      authStatus: 'checking',
      authError: ''
    })
    try {
      const currentUser = await api.getCurrentUser()
      session.updateUserSummary(currentUser)
      this.setData({
        authStatus: 'ready',
        currentUser
      })
    } catch (error) {
      if (error.isAuthError) {
        return
      }
      this.setData({
        authStatus: 'error',
        authError: api.getErrorMessage(error)
      })
    }
  },

  onRetryAuth() {
    this.verifySession()
  }
})
