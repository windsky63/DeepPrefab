# DeepPrefab

PCF/IDF管道预制划分算法，包含可选外部焊口表补充和独立模型着色工具。

- [运行及输入输出说明](docs/README.md)
- [规则清单与逐条说明](docs/规则清单.md)

```powershell
python -m pip install -r requirements.txt
python 预制率提高算法-重构版.py --input <PCF或IDF路径> --output <新输出目录> --jobs 4
python -m unittest discover -s tests -p "test_*.py"
```

算法按实际材料连接、安装、共面和运输要求输出S/F及每管线A、B…Z、AA…管段编号。外部表只补充业务资料，不控制S/F。模型着色程序保留，运行需Windows、Navisworks及本地审核模型配置。

本版本不包含多项目调度、历史预制率比较、项目源数据、外部表、模型、运行产物或备份。程序检查通过不代替工程与施工审核。
