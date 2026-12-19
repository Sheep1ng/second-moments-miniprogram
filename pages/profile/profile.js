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
    aiEnabled: true,
    aiStatusText: '已开启',
    isUpdatingAiEnabled: false,
    showNicknameEditor: false,
    nicknameDraft: '',
    nicknameLength: 0,
    maxNicknameLength: config.maxNicknameLength,
    nicknameError: '',
    isUpdatingNickname: false,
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
    if (silent && this.data.isUpdatingAiEnabled) {
      return
    }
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
      const aiEnabled = currentUser.aiEnabled !== false
      this.setData({
        authStatus: 'ready',
        authError: '',
        currentUser,
        aiEnabled,
        aiStatusText: aiEnabled ? '已开启' : '已关闭',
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

  async onAiEnabledChange(event) {
    if (this.data.isUpdatingAiEnabled || !this.data.currentUser) {
      return
    }
    const previousEnabled = this.data.aiEnabled
    const enabled = Boolean(event.detail.value)
    this.setData({
      aiEnabled: enabled,
      aiStatusText: '保存中',
      isUpdatingAiEnabled: true
    })
    try {
      const updatedUser = await api.updateAiSettings(enabled)
      session.updateUserSummary(updatedUser)
      const updatedAiEnabled = updatedUser.aiEnabled !== false
      this.setData({
        currentUser: updatedUser,
        aiEnabled: updatedAiEnabled,
        aiStatusText: updatedAiEnabled ? '已开启' : '已关闭',
        isUpdatingAiEnabled: false
      })
      wx.showToast({
        title: updatedAiEnabled
          ? '已开启 AI 居民互动'
          : '已停止后续互动，历史保留',
        icon: 'none',
        duration: 2400
      })
    } catch (error) {
      if (error.isAuthError) {
        this.setData({
          isUpdatingAiEnabled: false,
          aiStatusText: previousEnabled ? '已开启' : '已关闭'
        })
        return
      }
      this.setData({
        aiEnabled: previousEnabled,
        aiStatusText: previousEnabled ? '已开启' : '已关闭',
        isUpdatingAiEnabled: false
      })
      wx.showToast({
        title: api.getErrorMessage(error),
        icon: 'none'
      })
    }
  },

  onOpenNicknameEditor() {
    if (!this.data.currentUser || this.data.isUpdatingNickname) {
      return
    }
    const nickname = this.data.currentUser.nickname || ''
    this.setData({
      showNicknameEditor: true,
      nicknameDraft: nickname,
      nicknameLength: Array.from(nickname).length,
      nicknameError: ''
    })
  },

  onCloseNicknameEditor() {
    if (this.data.isUpdatingNickname) {
      return
    }
    this.setData({
      showNicknameEditor: false,
      nicknameError: ''
    })
  },

  noop() {},

  onNicknameDraftInput(event) {
    const characters = Array.from(event.detail.value)
    const truncated = characters.length > config.maxNicknameLength
    const nicknameDraft = characters
      .slice(0, config.maxNicknameLength)
      .join('')

    this.setData({
      nicknameDraft,
      nicknameLength: Array.from(nicknameDraft).length,
      nicknameError: truncated
        ? `昵称不能超过 ${config.maxNicknameLength} 个字符`
        : ''
    })
  },

  async onSaveNickname() {
    if (this.data.isUpdatingNickname) {
      return
    }

    const nickname = this.data.nicknameDraft.trim()
    if (!nickname) {
      this.setData({ nicknameError: '请输入昵称' })
      wx.showToast({ title: '请输入昵称', icon: 'none' })
      return
    }
    if (Array.from(nickname).length > config.maxNicknameLength) {
      this.setData({
        nicknameError: `昵称不能超过 ${config.maxNicknameLength} 个字符`
      })
      return
    }
    if (
      this.data.currentUser &&
      nickname === this.data.currentUser.nickname
    ) {
      this.setData({
        showNicknameEditor: false,
        nicknameError: ''
      })
      return
    }

    this.setData({
      isUpdatingNickname: true,
      nicknameError: ''
    })
    try {
      const updatedUser = await api.updateNickname(nickname)
      session.updateUserSummary(updatedUser)
      this.setData({
        currentUser: updatedUser,
        avatarUrl: api.resolveAssetUrl(
          updatedUser && updatedUser.avatarUrl
        ),
        showNicknameEditor: false,
        nicknameDraft: updatedUser.nickname || '',
        nicknameLength: Array.from(updatedUser.nickname || '').length,
        isUpdatingNickname: false,
        nicknameError: ''
      })
      wx.showToast({ title: '昵称已更新', icon: 'success' })
    } catch (error) {
      if (error.isAuthError) {
        this.setData({ isUpdatingNickname: false })
        return
      }
      this.setData({
        isUpdatingNickname: false,
        nicknameError: api.getErrorMessage(error)
      })
    }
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
