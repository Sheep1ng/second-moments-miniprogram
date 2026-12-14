const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')

Page({
  data: {
    pageTitle: '发布帖子',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    defaultAvatar: config.defaultAvatarPath,
    content: '',
    contentLength: 0,
    maxPostContentLength: config.maxPostContentLength,
    isSubmitting: false,
    errorMessage: ''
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
  },

  onContentInput(event) {
    const content = event.detail.value
    const contentLength = Array.from(content).length
    this.setData({
      content,
      contentLength,
      errorMessage:
        contentLength > config.maxPostContentLength
          ? `正文不能超过 ${config.maxPostContentLength} 个字符`
          : ''
    })
  },

  async onSubmit() {
    if (this.data.isSubmitting) {
      return
    }

    const content = this.data.content.trim()
    if (!content) {
      this.setData({ errorMessage: '写下一些内容再发布吧' })
      wx.showToast({ title: '请输入帖子正文', icon: 'none' })
      return
    }
    if (Array.from(content).length > config.maxPostContentLength) {
      this.setData({
        errorMessage: `正文不能超过 ${config.maxPostContentLength} 个字符`
      })
      return
    }

    this.setData({
      isSubmitting: true,
      errorMessage: ''
    })
    try {
      await api.createPost({ content })
      this.setData({ isSubmitting: false })
      wx.showToast({ title: '发布成功', icon: 'success' })
      this.returnToFeed()
    } catch (error) {
      if (error.isAuthError) {
        return
      }
      this.setData({
        isSubmitting: false,
        errorMessage: api.getErrorMessage(error)
      })
    }
  },

  returnToFeed() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack({ delta: 1 })
      return
    }
    wx.reLaunch({ url: '/pages/feed/feed' })
  }
})
