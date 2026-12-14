const session = require('./utils/session')

App({
  onLaunch() {
    this.globalData.userInfo = session.getUserSummary()
  },

  globalData: {
    userInfo: null
  }
})
