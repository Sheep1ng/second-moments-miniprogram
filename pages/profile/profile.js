const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')

Page({
  data: {
    pageTitle: '我的',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    avatarUrl: config.defaultAvatarPath,
    isLoggingOut: false
  },

  onLoad() {
    this.verifySession()
  },

  onShow() {
    if (this.data.authStatus === 'ready') {
      this.loadCurrentUser({ silent: true })
    }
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
    await this.loadCurrentUser()
  },

  async loadCurrentUser({ silent = false } = {}) {
    const requestId = (this._profileRequestId || 0) + 1
    this._profileRequestId = requestId
    if (!silent) {
      this.setData({
        authStatus: 'checking',
        authError: ''
      })
    }

    try {
      const currentUser = await api.getCurrentUser()
      if (requestId !== this._profileRequestId) {
        return
      }
      session.updateUserSummary(currentUser)
      this.setData({
        authStatus: 'ready',
        authError: '',
        currentUser,
        avatarUrl: api.resolveAssetUrl(
          currentUser && currentUser.avatarUrl
        )
      })
    } catch (error) {
      if (requestId !== this._profileRequestId || error.isAuthError) {
        return
      }
      if (!silent) {
        this.setData({
          authStatus: 'error',
          authError: api.getErrorMessage(error)
        })
      }
    }
  },

  onRetryAuth() {
    this.verifySession()
  },

  onOpenFeed() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack({ delta: 1 })
      return
    }
    wx.reLaunch({ url: '/pages/feed/feed' })
  },

  onLogoutTap() {
    if (this.data.isLoggingOut) {
      return
    }
    wx.showModal({
      title: '退出登录',
      content: '退出后，需要重新输入手机号才能查看自己的朋友圈。',
      confirmText: '退出',
      success: result => {
        if (result.confirm) {
          this.logout()
        }
      }
    })
  },

  async logout() {
    if (this.data.isLoggingOut) {
      return
    }

    this.setData({ isLoggingOut: true })
    try {
      await api.logout()
    } catch (error) {
      if (!error.isAuthError) {
        this.setData({ isLoggingOut: false })
        wx.showToast({
          title: api.getErrorMessage(error),
          icon: 'none'
        })
        return
      }
    }

    session.clearSession()
    this.setData({ isLoggingOut: false })
    wx.reLaunch({ url: '/pages/login/login' })
  }
})
