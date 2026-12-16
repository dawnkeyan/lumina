// 注意：Taro 的 React 版生命周期 hook 叫 useDidShow（不是 Vue 版的 useShow）
import { type PropsWithChildren } from 'react';
import { useLaunch, useDidShow } from '@tarojs/taro';

import { initAuth } from './services/auth';
import { track } from './utils/track';

import './app.scss';

function App({ children }: PropsWithChildren) {
  useLaunch(() => {
    // 冷启动：静默登录 + 初始化埋点
    initAuth();
    track('app_launch', {});
  });

  useDidShow(() => {
    track('app_show', {});
  });

  // H5 下 Taro 会把页面作为 children 注入 App，返回 null 会导致白屏
  return children;
}

export default App;
