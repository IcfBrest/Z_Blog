/**
 * 交互层入口：按依赖顺序装配各模块。
 *
 * 顺序有意为之：先由 motion 决定动效状态，再让世界线、辉光管、打字机、粒子与
 * 鼠标辉光各自读取当前状态，避免模块之间读到中间态。
 */

import "../css/main.css";

import { initWorldline } from "./worldline";
import { initMotion } from "./motion";
import { initDivergence } from "./divergence";
import { initPostFilter } from "./post-filter";
import { initTypewriter } from "./typewriter";
import { initParticles } from "./particles";
import { initPointerGlow } from "./pointer-glow";
import { initComments } from "./comments";
import { initSearch } from "./search";
import { initSealed } from "./sealed";
import { addContents, initFriends } from "./reading";
import { initAnalytics } from "./analytics.mjs";
import { initMenu } from "./menu";

function boot(): void {
  initMenu();
  initMotion();
  initWorldline();
  initDivergence();
  initPostFilter();
  initFriends();
  const article = document.querySelector<HTMLElement>(".sg-terminal__body > .sg-article-content:not([hidden])");
  if (article) addContents(article);
  initTypewriter();
  initParticles();
  initPointerGlow();
  // 搜索按钮依赖插件的全局对象，内部自带「晚到就等一会儿、实在没有就摘掉」的兜底
  initSearch();
  // 密码文章：只在不含明文、需要解密的页面上生效，普通文章直接返回
  initSealed();
  // 评论按需加载外部脚本，不阻塞首屏；失败时只降级，不影响正文
  void initComments();
  initAnalytics();
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}
