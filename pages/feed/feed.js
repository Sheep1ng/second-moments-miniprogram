const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')
const { formatRelativeTime } = require('../../utils/util')

function splitIntoColumns(posts) {
  const leftPosts = []
  const rightPosts = []

  posts.forEach((post, index) => {
    if (index % 2 === 0) {
      leftPosts.push(post)
    } else {
      rightPosts.push(post)
    }
  })

  return { leftPosts, rightPosts }
}

Page({
  data: {
    pageTitle: '首页信息流',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    defaultAvatar: config.defaultAvatarPath,
    posts: [],
    leftPosts: [],
    rightPosts: [],
    postsLoading: false,
    hasLoadedPosts: false,
    feedError: ''
  },

  onLoad() {
    this.verifySession()
  },

  onShow() {
    if (this.data.authStatus === 'ready' && this.data.hasLoadedPosts) {
      this.loadPosts({ silent: true })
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
    try {
      const currentUser = await api.getCurrentUser()
      session.updateUserSummary(currentUser)
      this.setData({
        authStatus: 'ready',
        currentUser
      })
      await this.loadPosts()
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

  async loadPosts({ silent = false } = {}) {
    if (this._isLoadingPosts) {
      wx.stopPullDownRefresh()
      return
    }

    const requestId = (this._loadRequestId || 0) + 1
    this._loadRequestId = requestId
    this._isLoadingPosts = true
    this.setData({
      postsLoading: !silent,
      feedError: ''
    })

    try {
      const posts = await api.getPosts()
      if (requestId !== this._loadRequestId) {
        return
      }

      const normalizedPosts = (Array.isArray(posts) ? posts : []).map(post => {
        const previewImage = post.images && post.images[0]
        const naturalPreviewHeight = previewImage
          ? Math.round(
              320 *
                (Number(previewImage.height) /
                  Math.max(Number(previewImage.width), 1))
            )
          : 0
        return Object.assign({}, post, {
          displayTime: formatRelativeTime(post.createdAt),
          authorAvatar: api.resolveAssetUrl(
            post.author && post.author.avatarUrl
          ),
          previewImageUrl: previewImage
            ? api.resolveAssetUrl(previewImage.url)
            : '',
          previewImageHeight: previewImage
            ? Math.min(340, Math.max(170, naturalPreviewHeight))
            : 0
        })
      })
      const columns = splitIntoColumns(normalizedPosts)

      this.setData({
        posts: normalizedPosts,
        leftPosts: columns.leftPosts,
        rightPosts: columns.rightPosts,
        hasLoadedPosts: true
      })
    } catch (error) {
      if (requestId !== this._loadRequestId || error.isAuthError) {
        return
      }
      this.setData({
        feedError: api.getErrorMessage(error)
      })
    } finally {
      if (requestId === this._loadRequestId) {
        this._isLoadingPosts = false
        this.setData({ postsLoading: false })
        wx.stopPullDownRefresh()
      }
    }
  },

  onPullDownRefresh() {
    if (this.data.authStatus === 'ready') {
      this.loadPosts({ silent: true })
      return
    }
    wx.stopPullDownRefresh()
    this.verifySession()
  },

  onRetryAuth() {
    this.verifySession()
  },

  onRetryPosts() {
    this.loadPosts()
  },

  onOpenPublish() {
    wx.navigateTo({ url: '/pages/publish/publish' })
  },

  onOpenPost(event) {
    const postId = event.currentTarget.dataset.id
    if (!postId) {
      return
    }
    wx.navigateTo({ url: `/pages/post-detail/post-detail?id=${postId}` })
  },

  onOpenProfile() {
    wx.navigateTo({ url: '/pages/profile/profile' })
  }
})
