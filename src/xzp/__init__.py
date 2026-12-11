"""自动批改学习通作业的读取与判分组件。

本包只做只读取数、渲染与判分；写分能力单独放在 :mod:`xzp.write`，
并且默认 dry-run，必须显式授权才会真正调用平台。
"""

__all__ = ["config", "browser", "lms", "pdf", "rubric", "grading"]
__version__ = "0.1.0"
