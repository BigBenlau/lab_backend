# Kanye Ye Wang 个人主页

`dist/index.html` 是从 [www.ye.wang](https://www.ye.wang/) 迁移出的静态首页。目录内包含页面样式、头像、字体及字体许可证。可直接打开 `dist/index.html` 预览。

简介、链接和照片由本目录维护。共享网关将 `www.ye.wang` 路由到镜像内的 `/srv/personal/`，没有实验室 API、后台或数据卷路由。修改“成员与校友”只影响实验室官网。

变更静态文件后重建 gateway。增加或改名文件时同步更新根 `.dockerignore`、`deploy/lab.sh`、`scripts/check_basics.py` 和 Nginx 路径规则。首次上线请按[操作手册](../docs/OPERATIONS.md#personal-site)先部署，再切换 DNS 和证书。
