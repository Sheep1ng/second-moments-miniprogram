const formatTime = date => {
  const year = date.getFullYear()
  const month = date.getMonth() + 1
  const day = date.getDate()
  const hour = date.getHours()
  const minute = date.getMinutes()
  const second = date.getSeconds()

  return `${[year, month, day].map(formatNumber).join('/')} ${[hour, minute, second].map(formatNumber).join(':')}`
}

const formatNumber = n => {
  n = n.toString()
  return n[1] ? n : `0${n}`
}

const formatRelativeTime = (timestamp, now = Date.now()) => {
  const value = Number(timestamp)
  if (!Number.isFinite(value) || value <= 0) {
    return ''
  }

  const elapsed = Math.max(0, now - value)
  const minute = 60 * 1000
  const hour = 60 * minute
  const day = 24 * hour

  if (elapsed < minute) {
    return '刚刚'
  }
  if (elapsed < hour) {
    return `${Math.floor(elapsed / minute)} 分钟前`
  }
  if (elapsed < day) {
    return `${Math.floor(elapsed / hour)} 小时前`
  }
  if (elapsed < 7 * day) {
    return `${Math.floor(elapsed / day)} 天前`
  }

  const date = new Date(value)
  return `${formatNumber(date.getMonth() + 1)}-${formatNumber(date.getDate())} ${formatNumber(date.getHours())}:${formatNumber(date.getMinutes())}`
}

module.exports = {
  formatTime,
  formatRelativeTime
}
