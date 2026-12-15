const api = require('../../utils/api')
const session = require('../../utils/session')
const config = require('../../config')

Page({
  data: {
    pageTitle: '发布到我的朋友圈',
    authStatus: 'checking',
    authError: '',
    currentUser: null,
    defaultAvatar: config.defaultAvatarPath,
    content: '',
    contentLength: 0,
    maxPostContentLength: config.maxPostContentLength,
    images: [],
    imageCount: 0,
    maxPostImages: config.maxPostImages,
    maxImageSizeMb: Math.round(config.maxImageSizeBytes / 1024 / 1024),
    canChooseMore: true,
    canSubmit: false,
    isSubmitting: false,
    submitProgress: '',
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
      canSubmit:
        Boolean(content.trim()) || this.data.images.length > 0,
      errorMessage:
        contentLength > config.maxPostContentLength
          ? `正文不能超过 ${config.maxPostContentLength} 个字符`
          : ''
    })
  },

  onChooseImages() {
    if (this.data.isSubmitting) {
      return
    }

    const remainingCount =
      config.maxPostImages - this.data.images.length
    if (remainingCount <= 0) {
      this.setData({
        errorMessage: `每条朋友圈最多添加 ${config.maxPostImages} 张图片`
      })
      return
    }

    wx.chooseMedia({
      count: remainingCount,
      mediaType: ['image'],
      sourceType: ['album', 'camera'],
      sizeType: ['compressed'],
      success: result => {
        const tempFiles = Array.isArray(result.tempFiles)
          ? result.tempFiles
          : []
        const acceptedImages = []
        let rejectedCount = 0

        tempFiles.forEach((file, index) => {
          if (Number(file.size) > config.maxImageSizeBytes) {
            rejectedCount += 1
            return
          }
          this._imageSequence = (this._imageSequence || 0) + 1
          acceptedImages.push({
            id: `${Date.now()}-${this._imageSequence}-${index}`,
            tempFilePath: file.tempFilePath,
            size: Number(file.size) || 0,
            uploaded: null
          })
        })

        const images = this.data.images.concat(acceptedImages)
        this.setData({
          images,
          imageCount: images.length,
          canChooseMore: images.length < config.maxPostImages,
          canSubmit:
            Boolean(this.data.content.trim()) || images.length > 0,
          errorMessage:
            rejectedCount > 0
              ? `已忽略 ${rejectedCount} 张超过 ${this.data.maxImageSizeMb} MB 的图片`
              : ''
        })
      },
      fail: error => {
        const message = error && error.errMsg ? error.errMsg : ''
        if (!message.includes('cancel')) {
          this.setData({
            errorMessage: '无法打开图片选择器，请稍后重试'
          })
        }
      }
    })
  },

  onDeleteImage(event) {
    if (this.data.isSubmitting) {
      return
    }
    const index = Number(event.currentTarget.dataset.index)
    if (!Number.isInteger(index) || index < 0) {
      return
    }

    const images = this.data.images.filter(
      (_image, imageIndex) => imageIndex !== index
    )
    this.setData({
      images,
      imageCount: images.length,
      canChooseMore: images.length < config.maxPostImages,
      canSubmit:
        Boolean(this.data.content.trim()) || images.length > 0,
      errorMessage: ''
    })
  },

  onPreviewImage(event) {
    const index = Number(event.currentTarget.dataset.index)
    const urls = this.data.images.map(image => image.tempFilePath)
    if (!Number.isInteger(index) || !urls[index]) {
      return
    }
    wx.previewImage({
      current: urls[index],
      urls
    })
  },

  async onSubmit() {
    if (this.data.isSubmitting) {
      return
    }

    const content = this.data.content.trim()
    if (!content && this.data.images.length === 0) {
      this.setData({ errorMessage: '写下一些内容或选择图片再发布吧' })
      wx.showToast({ title: '请输入正文或选择图片', icon: 'none' })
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
      submitProgress:
        this.data.images.length > 0 ? '正在准备上传图片' : '正在发布到朋友圈',
      errorMessage: ''
    })
    try {
      const uploadedImages = []
      for (let index = 0; index < this.data.images.length; index += 1) {
        const image = this.data.images[index]
        let uploaded = image.uploaded
        if (!uploaded) {
          this.setData({
            submitProgress: `正在上传图片 ${index + 1}/${this.data.images.length}`
          })
          uploaded = await api.uploadImage(image.tempFilePath)
          this.setData({
            [`images[${index}].uploaded`]: uploaded
          })
        }
        uploadedImages.push(uploaded)
      }

      this.setData({ submitProgress: '正在发布到朋友圈' })
      await api.createPost({
        content,
        images: uploadedImages
      })
      this.setData({
        isSubmitting: false,
        submitProgress: ''
      })
      wx.showToast({ title: '发布成功', icon: 'success' })
      this.returnToFeed()
    } catch (error) {
      if (error.isAuthError) {
        this.setData({
          isSubmitting: false,
          submitProgress: ''
        })
        return
      }
      this.setData({
        isSubmitting: false,
        submitProgress: '',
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
