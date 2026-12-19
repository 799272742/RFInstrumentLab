# YAML配置规则

- Step01～Step09单步正式YAML默认`run.mode: dry_run`；
- V8.1.5一键工作流YAML按用户要求交付为`workflow.mode: live_low_power`并从`step01`开始；
- 仪器地址统一位于`config/00_project.yaml`；
- 单步参数位于同编号YAML；
- 自动回归使用临时配置树，不改写正式YAML；
- 不使用argparse；
- 未实现的功放模块保持空白占位。
