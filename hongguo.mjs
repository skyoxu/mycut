// MyCut uses only jackotom/hongguo-drama's public web source.
import {createRequire} from "node:module"
import {createWriteStream, readFileSync, statSync} from "node:fs"
import {randomUUID} from "node:crypto"
import {pipeline} from "node:stream/promises"
import {Transform} from "node:stream"

const native = createRequire(new URL("./tools/jackotom-hongguo/src/native/hongguo.js",import.meta.url))
const hg = native("./hongguo")
const axios = native("axios")
const {readRouterData} = native("./catalog")
const {webMediaRequestOptions} = native("./web-media-guard")
const hosts = new Set(["hongguoduanju.com","www.hongguoduanju.com","applink.novelquickapp.com",
                       "novelquickapp.com","www.novelquickapp.com"])
const sid = /^\d{6,30}$/
const vid = /^(?:\d{6,30}|v\d+_[\w-]{8,128})$/
const limit = 2*1024**3

async function share(text) {
  let url = new URL(text)
  for (let hop=0; hop<6; hop++) {
    if (url.protocol!=="https:" || !hosts.has(url.hostname) || url.username || url.password || url.port)
      throw Error("share")
    if (!url.pathname.startsWith("/s/")) return url
    const res = await axios.get(url.href,{...webMediaRequestOptions(url.href),maxRedirects:0,
      responseType:"stream",headers:{"User-Agent":hg.WEB_UA},timeout:12000,validateStatus:()=>true})
    res.data.destroy()
    if (res.status<300 || res.status>=400 || !res.headers.location) throw Error("share")
    url = new URL(res.headers.location,url)
  }
  throw Error("share")
}

async function resolve(text) {
  const url=await share(text)
  const q=url.searchParams, parts=url.pathname.split("/")
  const current=parts[1]==="player" ? parts[3] : q.get("vid") || q.get("chapter_id")
  let id=parts[1]==="player" ? parts[2] :
    q.get("series_id") || q.get("video_series_id") || q.get("seriesId") || q.get("book_id") || q.get("video_id")
  if (!id && q.has("schemeParams")) id=await hg.resolveSeriesId(url.href)
  if (!sid.test(id)) return {error:"分享页缺少有效剧集编号"}
  const series=await hg.fetchEpisodeListFromWeb(id)
  if (series.series_id!==id || series.source!=="web") return {error:"官网剧集不匹配"}
  const episodes={}
  let shared=current ? 0 : 1
  for (const ep of series.episodes) {
    if (ep.series_id!==id || !vid.test(ep.vid)) continue
    if (ep.vid===current) shared=ep.vid_index
    if (ep.web_available===true) episodes[ep.vid_index]=ep.vid
  }
  return {id,title:series.series_title.slice(0,160),total:series.episode_count || series.total,
          totalKnown:!!series.episode_count,listed:series.total,shared,episodes}
}

async function episode({id,item,index,quality}) {
  if (!sid.test(id) || !vid.test(item) || !Number.isSafeInteger(index) || index<1) throw Error("id")
  const opts={sourceOrder:["web"],strictSourceOrder:true,quality,allowLowerQuality:true,
              signal:AbortSignal.timeout(25000)}
  const p=await hg.fetchPlayUrlSingle(item,id,opts)
  if (!p?.url) {
    const reason=p?.sources?.find(s=>s.source==="web")?.code || p?.code
    if (reason==="PUBLIC_ACCESS_LIMITED") return {error:"官网公开片源不提供本集"}
    if (reason==="PREVIEW_ONLY") return {error:"官网仅提供预览"}
    if (reason==="QUALITY_UNAVAILABLE") return {error:"官网没有可用画质"}
    const code=/^[A-Z_0-9]{2,40}$/.test(reason||"") ? " · "+reason : ""
    return {error:"未获取到公开片源"+code}
  }
  if (p.source!=="web" || p.vid!==item || p.spadeA || p.contentKey)
    return {error:"官网未返回可直接保存的公开正片"}
  const media=new URL(p.url)
  if (media.protocol!=="https:" || media.username || media.password || media.port ||
      !/(^|\.)(hongguoduanju|novelquickapp|qznovelvod|fqnovelvod|douyinvod)\.com$/i.test(media.hostname))
    return {error:"不支持的媒体地址"}
  const pageUrl="https://hongguoduanju.com/player/"+id+"/"+item
  const {data:html}=await axios.get(pageUrl,{...webMediaRequestOptions(pageUrl,{trustedOfficialDns:true}),
    headers:{"User-Agent":hg.WEB_UA},timeout:12000,maxContentLength:4194304,responseType:"text"})
  const page=Object.values(readRouterData(html).loaderData).find(x=>x?.seriesDetail)
  const title=html.match(/<title[^>]*>[^<]*第\s*(\d+)\s*集[^<]*<\/title>/i)
  if (page?.vid!==item || String(page.seriesDetail.series_id)!==id ||
      (title ? Number(title[1])!==index : page.seriesDetail.vid_list?.[index-1]!==item))
    return {error:"官网返回的剧集编号与请求不符"}
  const r=await axios.get(media.href,{...webMediaRequestOptions(media.href),timeout:45000,
    headers:{"User-Agent":p.userAgent,"Referer":p.referer,"Accept-Encoding":"identity"},
    responseType:"stream",signal:AbortSignal.timeout(560000)})
  const length=Number(r.headers["content-length"]||0)
  if (r.status!==200 || r.headers["content-range"] || length>limit ||
      !/^(video\/mp4|application\/octet-stream)/i.test(r.headers["content-type"]||"")) {
    r.data.destroy()
    return {error:"官网未返回完整 MP4 响应"}
  }
  const file="episode-"+randomUUID()+".mp4"
  let bytes=0
  await pipeline(r.data,new Transform({transform(chunk,_,cb){
    bytes+=chunk.length
    cb(bytes>limit ? Error("size") : null,chunk)
  }}),createWriteStream(file,{flags:"wx"}))
  if (!bytes || (length && bytes!==length) || statSync(file).size!==bytes)
    return {error:"官网视频下载不完整"}
  return {file,seconds:Number(page.publicVideoSeo?.durationSeconds)||0,quality:p.quality||"unknown"}
}

try {
  const req=JSON.parse(readFileSync(0,"utf8"))
  const result=req.action==="resolve" ? await resolve(req.url) : await episode(req)
  console.log(JSON.stringify(result))
} catch (e) {
  const code=e.response?.status ? "HTTP "+e.response.status :
    /^[A-Z_]{2,40}$/.test(e.code||"") ? e.code : ""
  console.log(JSON.stringify({error:("红果官网访问或校验失败 "+code).trim()}))
}
