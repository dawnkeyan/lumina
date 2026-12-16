import { defineConfig } from '@tarojs/cli';

export default defineConfig(async (merge) => {
  const baseConfig = {
    projectName: 'lumina-miniapp',
    date: '2026-10-20',
    designWidth: 750,
    deviceRatio: {
      640: 2.34 / 2,
      750: 1,
      375: 2,
      828: 1.81 / 2,
    },
    sourceRoot: 'src',
    outputRoot: `dist/${process.env.TARO_ENV}`,
    plugins: [],
    defineConstants: {
      API_BASE_URL: JSON.stringify(
        process.env.TARO_APP_API_BASE ?? 'http://localhost:8000/v1',
      ),
      APP_VERSION: JSON.stringify(process.env.TARO_APP_VERSION ?? '0.1.0'),
      ENV: JSON.stringify(process.env.TARO_ENV ?? 'development'),
    },
    copy: {
      patterns: [],
      options: {},
    },
    framework: 'react',
    compiler: {
      type: 'webpack5',
      prebundle: { enable: false },
    },
    cache: { enable: false },
    mini: {
      postcss: {
        pxtransform: { enable: true, config: {} },
        cssModules: { enable: false },
      },
    },
    h5: {
      publicPath: '/',
      staticDirectory: 'static',
      // H5 预览：hash 路由 + 手机模式端口（普通静态服务器也能直接打开）
      router: { mode: 'hash' },
      devServer: {
        host: '0.0.0.0',
        port: 10086,
        allowedHosts: 'all',
      },
      // 模板见 src/index.html（Taro 仅在 src/index.html 存在时生成 H5 入口）
      htmlPluginOption: {
        title: '拾光 · Lumina',
      },
      postcss: {
        autoprefixer: { enable: true, config: {} },
        cssModules: { enable: false },
      },
    },
  };

  if (process.env.NODE_ENV === 'development') {
    return merge({}, baseConfig, {
      mini: {},
      h5: {},
    });
  }
  return merge({}, baseConfig);
});
