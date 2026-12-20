const remotePathCache = {}
const inflightDownloads = {}
const MAX_CONCURRENT_DOWNLOADS = 4
const DOWNLOAD_TIMEOUT = 12000

function isRemoteImageUrl(url) {
  return typeof url === 'string' && /^https?:\/\//i.test(url)
}

function getPreferredImageUrl(url) {
  if (!url) {
    return ''
  }
  return remotePathCache[url] || url
}

function downloadImage(url) {
  if (!isRemoteImageUrl(url)) {
    return Promise.resolve(url)
  }
  if (remotePathCache[url]) {
    return Promise.resolve(remotePathCache[url])
  }
  if (inflightDownloads[url]) {
    return inflightDownloads[url]
  }

  const task = new Promise(resolve => {
    wx.downloadFile({
      url,
      timeout: DOWNLOAD_TIMEOUT,
      success(response) {
        const statusCode = Number(response && response.statusCode)
        const tempFilePath =
          response && typeof response.tempFilePath === 'string'
            ? response.tempFilePath
            : ''
        if (
          statusCode >= 200 &&
          statusCode < 300 &&
          tempFilePath
        ) {
          remotePathCache[url] = tempFilePath
          resolve(tempFilePath)
          return
        }
        console.error('[image-cache] 图片下载失败', {
          url,
          statusCode,
          errMsg:
            response && response.errMsg
              ? response.errMsg
              : 'invalid image response'
        })
        resolve(url)
      },
      fail(error) {
        console.error('[image-cache] 图片下载失败', {
          url,
          errMsg:
            error && error.errMsg
              ? error.errMsg
              : 'downloadFile failed'
        })
        resolve(url)
      }
    })
  }).then(result => {
    delete inflightDownloads[url]
    return result
  })

  inflightDownloads[url] = task
  return task
}

async function prefetchImageUrls(urls) {
  const uniqueRemoteUrls = []
  const seen = {}
  ;(Array.isArray(urls) ? urls : []).forEach(url => {
    if (!isRemoteImageUrl(url) || remotePathCache[url] || seen[url]) {
      return
    }
    seen[url] = true
    uniqueRemoteUrls.push(url)
  })
  if (!uniqueRemoteUrls.length) {
    return
  }

  let cursor = 0
  const workerCount = Math.min(
    MAX_CONCURRENT_DOWNLOADS,
    uniqueRemoteUrls.length
  )
  const workers = []
  for (let index = 0; index < workerCount; index += 1) {
    workers.push(
      (async () => {
        while (cursor < uniqueRemoteUrls.length) {
          const url = uniqueRemoteUrls[cursor]
          cursor += 1
          await downloadImage(url)
        }
      })()
    )
  }
  await Promise.all(workers)
}

async function resolveImageUrl(url) {
  if (!isRemoteImageUrl(url)) {
    return url
  }
  await prefetchImageUrls([url])
  return getPreferredImageUrl(url)
}

function logImageError(scope, event) {
  const detail = event && event.detail ? event.detail : {}
  const dataset =
    event && event.currentTarget
      ? event.currentTarget.dataset || {}
      : {}
  console.error(`[image:${scope || 'unknown'}] <image> 渲染失败`, {
    src: dataset.src || '',
    errMsg: detail.errMsg || ''
  })
}

module.exports = {
  isRemoteImageUrl,
  getPreferredImageUrl,
  prefetchImageUrls,
  resolveImageUrl,
  logImageError
}
