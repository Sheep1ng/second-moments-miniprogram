const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')
const { formatRelativeTime } = require('../../utils/util')

Page({
  data: {
    pageTitle: '帖子详情',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    defaultAvatar: config.defaultAvatarPath,
    postId: 0,
    post: null,
    isLoadingPost: false,
    postError: '',
    isNotFound: false
  },

  onLoad(options) {
    const postId = Number(options && options.id)
    this.setData({ postId })
    this.verifySession()
  },

  async verifySession() {
    if (!this.data.postId) {
      this.setData({
        authStatus: 'error',
        authError: '帖子参数无效'
      })
      return
    }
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
      await this.loadPost()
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

  async loadPost() {
    if (this.data.isLoadingPost) {
      return
    }

    this.setData({
      isLoadingPost: true,
      postError: '',
      isNotFound: false
    })
    try {
      const post = await api.getPostDetail(this.data.postId)
      this.setData({
        post: Object.assign({}, post, {
          displayTime: formatRelativeTime(post.createdAt),
          authorAvatar: api.resolveAssetUrl(
            post.author && post.author.avatarUrl
          ),
          isOwner:
            this.data.currentUser &&
            this.data.currentUser.id === post.authorId
        })
      })
    } catch (error) {
      if (error.isAuthError) {
        return
      }
      this.setData({
        postError: api.getErrorMessage(error),
        isNotFound:
          error.statusCode === 404 || error.code === 'POST_NOT_FOUND'
      })
    } finally {
      this.setData({ isLoadingPost: false })
    }
  },

  onRetryAuth() {
    this.verifySession()
  },

  onRetryPost() {
    this.loadPost()
  },

  onBackToFeed() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack({ delta: 1 })
      return
    }
    wx.reLaunch({ url: '/pages/feed/feed' })
  }
})
