const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')
const { formatRelativeTime } = require('../../utils/util')

Page({
  data: {
    pageTitle: '朋友圈详情',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    defaultAvatar: config.defaultAvatarPath,
    postId: 0,
    post: null,
    isLoadingPost: false,
    postError: '',
    isNotFound: false,
    isDeleting: false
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
      const images = (Array.isArray(post.images) ? post.images : []).map(
        image => {
          const previewHeight = Math.round(
            630 * (Number(image.height) / Math.max(Number(image.width), 1))
          )
          return Object.assign({}, image, {
            displayUrl: api.resolveAssetUrl(image.url),
            previewHeight: Math.min(900, Math.max(230, previewHeight))
          })
        }
      )
      this.setData({
        post: Object.assign({}, post, {
          displayTime: formatRelativeTime(post.createdAt),
          authorAvatar: api.resolveAssetUrl(
            post.author && post.author.avatarUrl
          ),
          images,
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

  onPreviewImage(event) {
    const index = Number(event.currentTarget.dataset.index)
    if (!this.data.post || !Array.isArray(this.data.post.images)) {
      return
    }
    const urls = this.data.post.images.map(image => image.displayUrl)
    if (!Number.isInteger(index) || !urls[index]) {
      return
    }
    wx.previewImage({
      current: urls[index],
      urls
    })
  },

  onDeletePost() {
    if (this.data.isDeleting) {
      return
    }
    const post = this.data.post
    if (!post || !post.isOwner) {
      return
    }

    wx.showModal({
      title: '删除这条朋友圈',
      content: '删除后，文字、图片和互动记录将无法恢复。',
      confirmText: '删除',
      confirmColor: '#B84444',
      cancelText: '取消',
      success: result => {
        if (result.confirm) {
          this.deletePost()
        }
      }
    })
  },

  async deletePost() {
    if (this.data.isDeleting) {
      return
    }

    this.setData({ isDeleting: true })
    try {
      await api.deletePost(this.data.postId)
      wx.showToast({ title: '删除成功', icon: 'success' })
      wx.reLaunch({ url: '/pages/feed/feed' })
    } catch (error) {
      if (error.isAuthError) {
        this.setData({ isDeleting: false })
        return
      }
      if (error.statusCode === 404 || error.code === 'POST_NOT_FOUND') {
        this.setData({
          isDeleting: false,
          post: null,
          postError: api.getErrorMessage(error),
          isNotFound: true
        })
        return
      }
      this.setData({ isDeleting: false })
      wx.showToast({
        title: api.getErrorMessage(error),
        icon: 'none'
      })
    }
  },

  onBackToFeed() {
    if (getCurrentPages().length > 1) {
      wx.navigateBack({ delta: 1 })
      return
    }
    wx.reLaunch({ url: '/pages/feed/feed' })
  }
})
