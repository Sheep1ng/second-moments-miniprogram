const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')

Page({
  data: {
    nickname: '',
    nicknameLength: 0,
    phoneMasked: '',
    defaultAvatar: config.defaultAvatarPath,
    maxNicknameLength: config.maxNicknameLength,
    isSubmitting: false,
    errorMessage: ''
  },

  onLoad() {
    const registration = session.getRegistration()
    if (!registration) {
      this.returnToLogin('请先使用手机号登录')
      return
    }
    if (
      registration.registrationExpiresAt &&
      registration.registrationExpiresAt <= Date.now()
    ) {
      session.clearRegistration()
      this.returnToLogin('注册凭证已过期，请重新登录')
      return
    }

    this.setData({
      phoneMasked: registration.phoneMasked
    })
  },

  onNicknameInput(event) {
    const characters = Array.from(event.detail.value)
    const truncated = characters.length > config.maxNicknameLength
    const nickname = characters
      .slice(0, config.maxNicknameLength)
      .join('')

    this.setData({
      nickname,
      nicknameLength: Array.from(nickname).length,
      errorMessage: truncated
        ? `昵称不能超过 ${config.maxNicknameLength} 个字符`
        : ''
    })
  },

  async onRegisterTap() {
    if (this.data.isSubmitting) {
      return
    }

    const registration = session.getRegistration()
    if (!registration) {
      this.returnToLogin('请先使用手机号登录')
      return
    }
    if (
      registration.registrationExpiresAt &&
      registration.registrationExpiresAt <= Date.now()
    ) {
      session.clearRegistration()
      this.returnToLogin('注册凭证已过期，请重新登录')
      return
    }

    const nickname = this.data.nickname.trim()
    if (!nickname) {
      this.setData({ errorMessage: '请输入昵称' })
      wx.showToast({ title: '请输入昵称', icon: 'none' })
      return
    }
    if (Array.from(nickname).length > config.maxNicknameLength) {
      this.setData({
        errorMessage: `昵称不能超过 ${config.maxNicknameLength} 个字符`
      })
      return
    }

    this.setData({
      isSubmitting: true,
      errorMessage: ''
    })

    try {
      const result = await api.register(
        registration.registrationToken,
        nickname
      )
      session.saveSession({
        token: result.token,
        user: result.user
      })
      this.setData({ isSubmitting: false })
      wx.showToast({ title: '账号创建成功', icon: 'success' })
      wx.reLaunch({ url: '/pages/feed/feed' })
    } catch (error) {
      const isExpiredRegistration =
        error.statusCode === 401 &&
        (error.code === 'INVALID_REGISTRATION_TOKEN' ||
          error.code === 'EXPIRED_REGISTRATION_TOKEN')
      const isRegistrationConflict =
        error.code === 'REGISTRATION_CONFLICT'

      if (isExpiredRegistration) {
        session.clearRegistration()
        this.setData({ isSubmitting: false })
        this.returnToLogin('注册凭证已失效，请重新登录')
        return
      }
      if (isRegistrationConflict) {
        session.clearRegistration()
        this.setData({ isSubmitting: false })
        this.returnToLogin('该手机号已完成注册，请直接登录')
        return
      }

      this.setData({
        isSubmitting: false,
        errorMessage:
          error.code === 'NICKNAME_TAKEN' || error.statusCode === 409
            ? '该昵称已被使用，请换一个昵称'
            : api.getErrorMessage(error)
      })
    }
  },

  onChangePhone() {
    if (this.data.isSubmitting) {
      return
    }
    session.clearSession()
    wx.reLaunch({ url: '/pages/login/login' })
  },

  returnToLogin(message) {
    wx.showToast({
      title: message,
      icon: 'none',
      duration: 1800
    })
    wx.reLaunch({ url: '/pages/login/login' })
  }
})
