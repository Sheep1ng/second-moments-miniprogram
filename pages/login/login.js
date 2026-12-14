const api = require('../../utils/api')
const session = require('../../utils/session')

Page({
  data: {
    phone: '',
    isSubmitting: false,
    isCheckingSession: true,
    errorMessage: ''
  },

  onLoad() {
    this.restoreSession()
  },

  async restoreSession() {
    const token = session.getToken()
    if (!token) {
      const registration = session.getRegistration()
      if (registration) {
        if (
          !registration.registrationExpiresAt ||
          registration.registrationExpiresAt > Date.now()
        ) {
          this.setData({ isCheckingSession: false })
          wx.redirectTo({ url: '/pages/nickname-setup/nickname-setup' })
          return
        }
        session.clearRegistration()
      }
      this.setData({ isCheckingSession: false })
      return
    }

    try {
      const user = await api.getCurrentUser()
      session.updateUserSummary(user)
      this.setData({ isCheckingSession: false })
      wx.reLaunch({ url: '/pages/feed/feed' })
    } catch (error) {
      this.setData({
        isCheckingSession: false,
        errorMessage: error.isAuthError
          ? ''
          : '暂时无法验证登录状态，请检查后端服务后重试'
      })
    }
  },

  onPhoneInput(event) {
    this.setData({
      phone: event.detail.value,
      errorMessage: ''
    })
  },

  async onLoginTap() {
    if (this.data.isSubmitting || this.data.isCheckingSession) {
      return
    }

    const phone = this.data.phone.trim()
    if (!phone) {
      this.setData({ errorMessage: '请输入手机号' })
      wx.showToast({ title: '请输入手机号', icon: 'none' })
      return
    }

    this.setData({
      isSubmitting: true,
      errorMessage: ''
    })

    try {
      const result = await api.login(phone)
      if (result.mode === 'login' && result.token && result.user) {
        session.saveSession({
          token: result.token,
          user: result.user
        })
        this.setData({ isSubmitting: false })
        wx.showToast({ title: '登录成功', icon: 'success' })
        wx.reLaunch({ url: '/pages/feed/feed' })
        return
      }

      if (
        result.mode === 'registration' &&
        result.registrationToken
      ) {
        session.clearSession()
        session.saveRegistration({
          registrationToken: result.registrationToken,
          phoneMasked: result.phoneMasked,
          registrationExpiresAt: result.registrationExpiresAt
        })
        this.setData({ isSubmitting: false })
        wx.redirectTo({ url: '/pages/nickname-setup/nickname-setup' })
        return
      }

      throw new Error('服务端返回的登录结果不完整')
    } catch (error) {
      this.setData({
        isSubmitting: false,
        errorMessage: api.getErrorMessage(error)
      })
    }
  }
})
