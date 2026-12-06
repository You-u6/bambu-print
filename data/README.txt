这个文件夹保存面板的本地数据，请不要随便删除：

- history.json     打印历史
- queue.json       还没开始的排队任务
- uploads/         上传的 3MF 文件
- thumbnails/      模型预览小图
- logs/app.log     程序运行日志
- logs/actions.jsonl  控制指令和 GCode 操作记录
- .session_secret  网页登录会话密钥

Docker 部署时，这个文件夹会挂载到容器里的 /app/data。
升级或重建容器不会丢；删除这个文件夹等于清空历史记录。
