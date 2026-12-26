# 第三方代码声明

## nonebot-plugin-fortune 0.4.12

本项目的 `scripts/patches/nonebot_plugin_fortune_config.py` 包含依据
[上游配置模块](https://github.com/MinatoAquaCrews/nonebot_plugin_fortune/blob/v0.4.12/nonebot_plugin_fortune/config.py)
修改的代码。`scripts/setup_new_community_plugins.py` 使用此文件构建兼容安装包。
本地改动涉及 Pydantic 兼容、自动更新默认值和配置迁移。

以下为该组件的[上游许可](https://github.com/MinatoAquaCrews/nonebot_plugin_fortune/blob/v0.4.12/LICENSE)。
适用范围限于相应的第三方代码。

```text
MIT License

Copyright (c) 2022 KafCoppelia

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
