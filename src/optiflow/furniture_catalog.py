"""DIALux 家具目录元数据匹配、高度推算与三档落位规划（纯标准库，零模型文件依赖）。

数据源：`DIALux家具库清单_20261007.csv`（494 条实测包围盒 + DIALux evo 14.0 对象目录精确分类/中文名映射）。
加载顺序：显式路径 → 环境变量 ``GUANGSHU_FURNITURE_CATALOG`` → 外置目录仓 → 内置压缩 494 条清单（打包版离线可用）。
显式传入不存在的 ``catalog_path`` 时诚实回落纯几何启发式（``catalog_source="geometry_heuristic"``），绝不伪造目录命中。

三档落位优先级（``schema_version="3tier-v1"``）：
- Tier B（``catalog``）：DIALux 内置 494 家具库（精确 UI 分类 + 精确中文名 + 旋转 + 目标尺寸）
- Tier A（``import_3ds``）：本地 ``.3ds`` 模型导入兜底
- Cuboid（``cuboid``）：参数化长方体几何兜底
"""
from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ._m3d_geom import compute_placement_pos, get_m3d_geom, wall_facing_rotation_z

__all__ = [
    "CATALOG_FILENAME",
    "BUILTIN_CATALOG_SHA256",
    "SCHEMA_VERSION",
    "TIER_B",
    "TIER_A",
    "TIER_CUBOID",
    "TIER_B_MAX_SCORE",
    "resolve_catalog_path",
    "load_all_catalog_entries",
    "load_builtin_catalog",
    "load_furniture_catalog",
    "match_furniture_item",
    "plan_furniture_from_ir",
]

CATALOG_FILENAME = "DIALux家具库清单_20261007.csv"
BUILTIN_CATALOG_SHA256 = "bb13bd4c280d655f31973b3ebdbd81c64907460a9b73b1023f162a6c997cba1e"
SCHEMA_VERSION = "3tier-v1"
TIER_B = "B"
TIER_A = "A"
TIER_CUBOID = "Cuboid"
TIER_B_MAX_SCORE = 0.85

_TIER_TO_MODE: Dict[str, str] = {TIER_B: "catalog", TIER_A: "import_3ds", TIER_CUBOID: "cuboid"}
_INDOOR_CATEGORIES = frozenset({"Moebel", "Buerozubehoer"})

# 类别 → 优先匹配的 DIALux 子目录 + 无目录时的几何兜底高度（米）
_CATEGORY_SPECS: Dict[str, Dict[str, Any]] = {
    "table": {
        "subcategories": (
            "Tische",
            "Tische\\Graphis",
            "Tische\\Nomos_detailliert",
            "Tische\\Eckschreibtische",
        ),
        "default_h": 0.75,
        "clamp": (0.68, 0.82),
    },
    "cabinet": {"subcategories": ("Schraenke", "Regale"), "default_h": 1.30, "clamp": (0.50, 2.30)},
    "chair": {"subcategories": ("Stuehle",), "default_h": 0.85, "clamp": (0.45, 1.15)},
    "sofa": {"subcategories": ("Polstermoebel",), "default_h": 0.73, "clamp": (0.55, 0.95)},
    "bed": {"subcategories": ("Betten",), "default_h": 0.68, "clamp": (0.50, 0.90)},
    "whiteboard": {"subcategories": (), "default_h": 1.20, "clamp": (0.90, 1.50)},
}

# 494 条实测清单压缩数据：[category, subcategory, file, dim_x_m, dim_y_m, dim_z_m, dim_source, name_main, ui_category, ui_name]
_BUILTIN_CATALOG_ZLIB_B64 = (
    'eNqtnVl33Da2qP8KV7+mW7cIDsV6tCY7J063b5x7cldOetWiJEqqVqmoy2LZjp/iJJ5iO4rjKZ7j2PHQiad2YjuyHf2F8x+OWCU99V+4mDiABECgnLVsSUVs'
    '1P64gb0xEAD/67/+NOkHg9XgT3/+E/w36Q9WG+bEqrUAP1gTDfjTnrCzv9f8qB+gpEXfaJjG/zKG35+Ff8ALydHnW68uwj/olb//mfPFgH6xOeFkP8nXM18M'
    '0i8GlS8G/C+2si9uZD+tiaZT/mYr/War8s0W/5ttLnLFFnb6xXbli23+Fzv0i20KS0wNKshO+s1O5Zsd8s2DIAoPD+aC5TCIiIKpcHVtEAdRO6ZKGhMA/3Tw'
    'T8bgqawRQ0Wj879uf3kWKfrqRnL05+TR8+ToC/iRXheom44G8ytBlOmyWzbR2SK/QFHfWtTpIXXwrk6eS848GV7bMMyqxmKiXG3hJh3PFSum4vg+828HMtVA'
    'pHq221mbWvajXLVHflpNXEs8tuohcQPLIxtffjO8vsm75yylTmtbQy9RW1AMhIqFt/teuNYJokIJe80mKWmXuJtb1LoCpaNex+jHUfgPqDe5c4bYs6o4TxJo'
    '3uuvxeFaptdqtehvct9WgyniFb/XC+LYP+AbcSeIw5WwF6Ab//n89iOo5Wdh9S4JCGD2TeUg5PabgGJ4RYz/vvnfV6DarZf/3NrYIF/JK+5SulBpobSlavdN'
    '4WJmvhbUqBUW+T4fFflKGM2VlNOfjN2hMHSsOb+/EiCC5OGl0cbL0eNznALPkgR6P5z9sD3Z6S7055c70WoeUkjkMmkAw9UgUw/zGOFc5B8OD6z4WRRLnq4n'
    'v10QxTKaqkTRXu3E7Q/9fuzHg6iMZDeETPk3GPAbjPQbSoTv7Jx/NLr6nRw0FRLxBt1gMexV4j35yToJlc3i/ePrfNXwOtI26y9Hh4PBEm27dg3isD0XdJaC'
    'rP0ycQxoZs1jpgnJGlgWqXr6bPvkv7bf3IUJO0fObb94vH13PfnqC6QtSxIpXIr8QdYQNy3SVFr4k21XVCJppPHIE6HGLEmkMYz8XuEeAQmv+KdbUUiEUbvy'
    '4LJIZZ4kUhmFsaI+KInub+MH4f1lSRxlk4M+1QNgi4lUwHJrkk6IWVE2N+gjlz7689bGHa6uPImj6z+CYC0vOJf0JFtE6wTjMP+AkkjRNyeHlx/xFWVJHEV7'
    '3/so1WOTjh+8OYeoK6p5z1/twMqPWqV7yZlbfEVZEkfRvs78yiC/J3QnzoSV/Z0pOuBHwYFwCat6si5UlSUhVbuDOdhNXECaZjq9RYja7QS9ZXitjz19jz/o'
    'p51zWGjImiaYaHjoPr0JyzOLAMtQFil/9Pzfr3Gbd+fizhf38/p4YjN5eoq2OyqKs857A/dVW9jXm6zHQ50g1fmtUCdQ1pn160n/mKpuTrSAXVJrpWrPCdVa'
    'ymrtvCpRtU6jRWxsgpJiO1V8XqjYVlbssPfrTZCSbZR0OqnOC0KdjrJON9XpZjfLVeqmSi8Klbplpe/2FgawG9gJcNiBzVY6siQFaTr4l8vqgr22OEStZNoo'
    '3akqzJMkGrO/U5+xiVoLuo4HcB1mFJsTRgd+QJpf/Jh8/TnptJUUpykqegGrFwBs2hbrM6CsFQi1AiWtFmvkTCtzr1ZZqyXUWvGb98OFQTf45JNpf34ZjzLg'
    '7wX4nxnRkp+wy+ayIxI/hs1XuIgU//YMVprh979xNP/2bOfW8xq9H/ndVaS2bTqHTCd32ZaTVy3402XCcprJwJkQxdWryfVbEAQqJBc5OFUZRTTQOAQaaWtL'
    'y6ORkrHDpowM5ymT4Ys1ZERGlQzeRuoXgBjLJBMnsEVptPhkKE+FDF2sI8MyimT2ocLcCP5qQH87Ey7uqFTJYJ4yF7xUQ4UkFJmaGZMz0cI9fcQmRWpWkZq1'
    'SE11pFaG5MLxv1f4LWZqVZlatUwtOdNiGK0GPdQzGnTjQhhwaBOWz8hlPHsDv/cX3I/FgWB48VqmjdO2FFNVOPb7cRx0BSSlecwPOguw454GpBPHk7uvRDFp'
    '6+XJ7Xvf6nAsBwsCCsBSIMkUYuf84503m6OvnovsURYQoMxE8M7g6DPs93FPvt8PesH8SsAJ0hY7IzhzKA6iDmyB58Ooh2fqoCYEcel+8uorTmUppirRwL7I'
    'EhwxMSgOD+U/YY4FNNT5+sudiz9wVB/9MVm/raW0vdeHQ+eqfr4pSB4jz4PHQkgpHEBchDe89fIUp8peO7lz5NHw9pXRlS91EGeDXh/aHn7uduLD7bko6MQl'
    'SLMKyeYycC7cV3sz+ucljs3I9bGB2oNgLojaM/MrzAwAF+2jTm8hPGj0YW7IFfoLBmz+/R78t9QN8FzVnZ3rP4hImdRxeOHvVb+rbUGSDVW7f37JBaPXx0ca'
    '14Y9P4rg3zwjiliZVCXi3X7kLynEiSUsBwHg8DXZ4Iy76HUlpe/2eqrx6d1ev7MQsNHp2FFZdMpSlVB0AsRUeCCIYPA+6HdX8KSCUkzY/vXJzpFzujR4GnLf'
    'YtDpBlGvHq0Qs9DsY5oRtbfnHw9vPt169Z0KbvLtaSicPPxGk3v//LI/WCSVv94Dpzv9ta7/qXGQVHZUqBdGdzb4ASxL0gbRCv7FjGwLAI2TQUCzEENR4/As'
    'KRR+mxto74fBOOilCd1Ob6VfiiYaN8V8mYG/TH6j7yQv7m79fg8mDE+80LprNucfaIIomF+O+/WVTc0G5NvqjLD+bFwjFHPqG2EpiKE/x5o3S3Phvu6xnSvn'
    'ZV5WEhgbcXyfS2krvseiKXmgPMv4N6fRkJdi3ELnAGzGyj2iZP006vPUlg5XTP82xsfnYtcC66HiP7shGrrUV53uYIU8ftz+/bedS79wuiPkukDz36AhCqon'
    'YYMe9khUNbnKmREcETcOdIMDIZ4hwSFu57tnyfoT/jQik67PBLihXsgEykyghgnoMcEeRhwomwlL457rQ1giRCOv51pI1aIhoVuj2NYin5YbjsqScmPTx6AC'
    '3JAtpgJlKlBDpVpy0OnnsKJ6M02RrjYUnw97n+Ie/8/b974VFRyTKoD5+GAHksCoXjZTaVIAVGkINZoqEegfU3N7VhoUuSy0qMKVXggHZ2gSZzlYzdDeIVEP'
    'Bh5uTOQJaUMvRfBjNsUEREVIjdanT1bu3BMZL08aD2UcK+71YcVMq9ef0xYGDa0Ko7yU653kzAWJUQVy2jdT7E87uKWpDbKlGCuPsPpExRhbT/THxVgxEdPh'
    'VjASDmileCaPZhpMab0L0IPOysMoTpilGQyaAXGducCvU+T62Cw13axGdbrnz0a/s7oGu1bcbhbG4TdPTPofAAzehhiUkUENMvgjkK23QbbKyFYNsvVHINtv'
    'g2yXke0aZHsM5LgTLKq7FJIm/jQ8eXz7mzfJtScix2IExuPSdy+jKxjBZChi7yqKvC0vGBcYcIhBPTF4a2JrXGKLQ2zVE1tvTWyPS2xziO164nG9q334YNDR'
    'a7mwm6XZCG2Nv5UE9En1IVk+Edbb0YzTwC6EgzlRAyvmzFO1aef83kK92WhdXO6gFaX9OPLX8IOoc8kJ7oOoS8Ovvx0PZYyoWYRi7UYAjeTx73Dkt/XmzOjN'
    'I5H5tJn3+N259GO7bkqIXbXmdw8EMXpIlU0OJXd+S55+LpoiYlJLhPv9lQiS+IMYP92f9PudbmfFT9dg0OfXhAC0yh3gw1gYjxB+2f5xMznxIDlza3jhcvL9'
    '57xxQkVGDvPXYLAUxp20JE26yqBJmEr7lXqdYHDQQPJ97JXDi0+GD08nv79IXq+LiDgyZaLYX4jzlYW7ujGkyxarNulCP7Q8BVgTTXafU9hdMOYGne4CrF94'
    'V9mle8mrjdHDs7xWuJiowgD0GQDDAGQMQIkhW8cK6LSGRZeqtYCIwWIYLBmDpcRg6zPYDIMtY7CVGJx8ralNFirRsnBFCA6D4MgQHCUEVxvBZRBcGYJbg7C7'
    '6/cX/X7fXwjylb4k6jqkijJ1Eon3DdjAQXm8CubV6NsviKrRyQfDh7dhOOU0ClwxBPZ+CEN+F8WjIKZRDP5hMgtN0Hry/Fdjgl0+ieWLS0ySja+Ikz56njw9'
    'mu/zSVNkapnlGVShOQHEeosLMwSKsxSxYsC7X3PCI5sWXbusF5TvFwjvF0jV8u+3IdZbvl8gvF+R4ve6nV5nZQ5+zNSaxL4tslXSsxnv3xP21zox1DkX4HVX'
    'l47Cb+doJdcZndNBv7PUW0FVtrMSRJ98sqt7wI+MXX43DpH3od/GPrT9wtgVrc4v+518LxVlcT2OKXgZIVrx8s5n3yc3Tg1PPh+ePDW8c7S6n0kmrH8T++Mw'
    '7BpmvjHOLv6ynSo9zZFhD69vJsefiThpqhxsdxBFHePDCeODThAfCLp4NePMtLHrr9PG5N7/M4P2mxYt7JJtah51L6/JLPGt5qQbjM5d3z75L2im5OE3nG1i'
    'JYG3JP7Qhx3yfDMv+WmSPWxuoynkxfkY3luna3iJgD7vx+/u/njX7pJtLboZlu4+brqMaYtZICT9KDLpx6hu1tbKvYExFUZzg36HtGypW+ydAsaezkJuxCZF'
    'IjZkTFjJhPdFU6/49+vT8PLoyqPkxPOq+/PFxkbWpmVBp4CccAqMjWax1qS7j5tWFrR4fBbfmpaaNa23tKalTVsBrUXUg9sfLvq42Ji6adKdxLzCLuVAhP+6'
    'nKyfJdeEdqzKjMmph8jSybnGJLJYy3n1WBbHcpahYLpMaExSPUiWTw42FlHJcrSHwfMJJkMRTMFsb2U0S4uuCCYjqkF534/mg64xGQUDNoJ8hES6nxZiMnWC'
    'BinKpsOPJDQfaobP3d3+cXPn+GluV4xJ1WPcGx40YtzW7901NfXu30xjsutn01fZjnyHbshnBhCCvOhR/auzsEcwuvkIdgpoWpWaJ/S28B8td+JgTHicl5zp'
    'UQ/PE3o7eMBYHsZJN6emHWEhPJBYHqhYHrw1fNHyuvBiywMVy9fCd4K+ccDvGQtBZHwQLuOds/iGwp5f6nc23dQlSR+5yQ49Stkgc35F1P1MXvyS3Lqxc+XY'
    'zue3FRxUCotsV+zSm+QgCvoLHR4jwM0ykunSDIjYUQ5NZd6GGw/W8mFIizomPfiEbcpKuUrA3DFeWYBB3Rd20fz8avrZDKI2Cv15p84ko8y0b8ds+YfSxr5w'
    'mR6Dkpy5sLWxQVoEzoxFMVXKAPgMWQvPMgCWYf20jKGYKmWw+AyA9i9KDFDawA0mWv5yUgLApEoBJrvh/EoffiezMCgtB/KTbRmzHNlqerr858Km0B4lAUWi'
    '4sIgNaLS4iAxUVlAkYhZGKSGlC23p8t/JFYqCUiZppY73W44iPvxYDl3atc2yW8aOd0WQ4Uz/QXmMtLZpq3N68MrF7kdmjxJCkI/sxyOSasvCS6t0lFpKEsU'
    'xGjVXhevunyc3PiJC5EnSSH2B/1+0G2vDObQs5/cHCCfcm2UZsJJFoNmQQ3fT6e23pwTFQ6TKmdBFaU0E2vTeUDC4zXMShe4MBUrrB9ZUr1+ZkrWnKAH1zXp'
    'HBk+JpDVX5ySFdogS2IAPgiW/G6Aj9hAG/Ub7f898BciP2bOLqRHa5U2CNMcxsoBnAOqT68MH94eXvwtefNDtU5kIjh9eOO5BMdqtJd99NQ1e0Sd4WSTcQyN'
    '1TCW/d5SB+/JoBeGpz9HWrggebIAwmwcMkGjjU8JidDVjMPM+8fmBOMgNJNBTgyJAuwl6UUCsfXb3eHNaxwmnpQYDRWXEM11OCVm0hIro6GL9WgVKQEaIFYL'
    'Or0+9IvOUkYGspMeISUzH0nzGAHeRonrEr2CVHHLj02Xo6AlGdoscVhheflw9GCjlqgoJeYCltxEYMIqU8EsJQuhKzKeQrqcRGohAQprIKyq1kAVKQGWBW1p'
    'cas3nYcwsw85F8lUqt70Yk315kmJ0QSeV0Are57F8zxLyfMsdc9zoSis7mRswbK5hdJk4xXJBIcdJBNBoxe3H/2+/egWvzQrInwoyI59kEL5g9UYb/rNG9iC'
    'JzJkNGdKNlgN1xaCLl54nyaRqkS2nHEpRYJi1mqrA8StDii3OkDe6gCFVsfjh8/0WFVeyPLK0dOTB09PIXZ6gtCpwJEHBk8lcHrKcdPjh80iUilWeeWo6cmD'
    'pqcQMz1ByKzHYAxTHzA95Xjp8eptysOpt16p2nrSWusJK+3++eUIKl0pdknAhzAyZivh0v6IA8T9ETAdhlG/2BdZP71z6b68I5KJiIEAHyg/drrMA8o8oJ4H'
    'qPPAiAnx2/BaBybHLBUN0M3MZkyEhvnQaRto6Y+xkNLR68NXZ4V0FREpXdOph2uUjjAn+Yz9HDh4uYaNkRCi2Y1DbqO9O/LXljv5AN4urNJgV2dgeYPKQxby'
    'efjVm+TpSS5KWaCG5K/haqjOgaVzilMnh9eP1bOUxIREDqlT4eJiVlzZMgW6loeZHCTyBpaHUPTj1suTydPPuTwVCRkKgCjI29rdTgnGJVHRLLHADAbyNqMb'
    'LMaEB11KXtwVVZuKhBJPFGjyRJ2l5SLQ+rM6oEyiDkhYVnycQlGhj6Orv4x+OiUjySWEJC37kNloVlyKTjU4JqfikCwFr6IXJFWnIlHHwzqWAk3qW/RjrXMJ'
    '5KRcdrkFychosLbLYHahCaGfJS1IRaKORl5qPBq20JCyq1dlhcZI1OHICo0HUywzu6FWZnZDq8wcU0JVbsCwfJEKflKB4ojJmGDbKis4DhVsHJmCg59hJZGU'
    'GyPAssD2fLlLHymx0722DZiVYi3LLT1MQlO9eFS4c/Tb5Jt73LnePEmkFw2XseZ8jaJrWsXHWJ7HPGD+2+JiZz4gs91mdvIuVMF7b0ExsZYgX9zlNIu/WpZI'
    'P2D0A5l+INI/HQXLZQPY6ZQBcReTnVs+2DkQdAsGuHpj+9UP5CkpPT679JKQS6e238iNkEEUbOC26IS7SSf8hRSgQvGtjKLeFNY4FFaF4pyMwhJRzEYBenxw'
    'EG0gKrxCgU7ttmhnl32FwpTfizvdAJ8CQB/DDD//efv451yvyJMECHvDQX6iP12SZEJ/oM8cHPZdGtkTzK3XsM/8L/6TnyxJoPIjP4qDXhsUNsyhZXkedQT6'
    'DNcrHbaL8hiAbpnbenlna2Mj2UhDQeVwvzxVDmEVIGBjoQRhZRAnpRAnayHojmf0FJeNiHSA2DBpWGICYpbLwLnQU5dHn6E9w6L1yMVUhuRDvKuMPouAw4p+'
    '7PcW/Kj8sIOuPwXlpx1wlJDmoI870Ljh++PJ8WPcFQkVCTGMJ4TxBDBeBcarhfEUYNCcOuxjLATd2M8rSmEYX0Ih8gaWT2fuUeeBy1BIFKt3We2kPMTaXVa5'
    'K9HtKqiuFAMQ1wlQqROgtk4AtToBcJ1g7eBJ7eCxdvAkdvDq7OAJ7eCJtZfs4NXaQaU62uLqaJNXcSzC1qHnrxakczvYsspo11ZGW1gZbZ4ZbLYy2pLKaNdV'
    'RqK68oi+TjnOsJJrR8PSi78JAUhyLUalLthin7ArPmHX+oSt5hO20CdEFvHY4vAkxeHVFYdXLY5a5UxxePLi8NSKwxMWhyfmKBWHV1scKq7pCr2DWzFc1jtc'
    'iXe4dd7hSrxDojwvDlfuHa6ad7h873DF3uFWvMOt9Q5XzTtcXDd89FquXlCqok66C6QykQwL2jd64fKnlAV+3v7yCp8Cpu1CG5PqGHgeKrKGx1YJT1IlvLoq'
    'IfRQiXKmSnjyKuGpVQlPWCU8MUepSni1VULFQz2hh3JJPNZDPYmHenUe6kk8VKI8Lw5P7qGemod6fA/1xB7qVTzUq/VQT81DPaF3iCziscXhSYrDqysOoXdI'
    'lDPF4cmLw1MrDk9YHBKOUnF4tcWh4B14oUKj0X4v7C2iuebDzOKDdPjVNCvLD2AmI800H6RrI+DFrddXth/xF6dXReRQ/DDe4obx9LuzOJ5e4AbyNFEeyUFD'
    '0pqIMbwShSeB8BQZqv6SLg9pAo7+1F/oR2FpSP3Fdg45Tjs84BcW6dr0kSxItyQzd49zGCgHevCIPwx/vJAcO8ZdlEkF7jxMrklqqEsWhMyHg0oIpa9+NZnp'
    'KiJvrGWzVvSCaMcEmyxkcHkI6c8qglsicKUArpL+UsRoSLpYlR5WbQdLrX8FpVp8Q7QEhmiVDNGSGqJVZwiAnIGpkmRlMprBdfIVHzkBypDWSPJBUiOpQE2N'
    'bDpt2CDEUdiOBoVVL02nsOW9UT5Tp+kYJJOBMkEY9NTkGsJInqxzzVEWEMEcynn+H7OKOkdy+ESHcqh8NTW5TBZKi9EqMnw6blPXkDR1lZautqFTa+emwl7s'
    'wyAeMYcEN8grc9FRENkO3cJJzzSL0cVn8uJzd4fnn482nnGfhDGpdRQrXdikCCgcPgXOQl6hKqMopnIoPvlkZn4F/hEFnbk45SpdMor7egCdaOKFGW6+bHcP'
    'OftasE2NFRgXlNlco0Na2mIjQy0JcFHpA9P0Snuf+Y4FnTFCu1wyOmYYxhQyzmQUM6EHPPhgDngRhYHt31GPkvcIki+mTblwaCzOhUMCUqBGCpRJ3zcLiI1i'
    'B4iPiOQZtp0LmypWLIopspUW7HoSrAKRGEJVr50pBrWK7YJmW6zaVtXt8Ef1XN1OQbcj1u0o6gYV3yIQIJ2E5EEAnm8BNd8C4/gW4PqWXedbgO9bQM23wDi+'
    'Bd55HzCGrAF8HzBcucNIuYpi6lyZ6RTJSjbLlVpqbJYqm3r1L1pLDKGo134nCzdWvUWQdK4dfRIC4ERlBpAxAAUGwDAAGYPADniZFBwEw65Qt9sJopiMX/8v'
    'miVAnQ7Yo8o6SuUZjOywDq80UEa5SZcFvUEv7WblMwekk0KXWcnmM8qC2reAeyPj3wPpzAhuAndfVG6iJKh1E25NMaBDyxzRLcBx5wF0Fm9UuQOUpFIKPDkt'
    'fq+W32vYIn5PzO8p8ntvzy+vQ3U3QHMbU5wbUKhBPDnlG8hHRbwV7o5HV063PP64KF1CWbt4UrpsMgX8OOigM5fj0rOMGNqnJ3jOZk40TZvzNCMOVnrMYxV6'
    'Dun5+6OfTo3Ovxpe3xQ+1eCIKuGmU6fhci9o74X2KcyUuIV5S3PCYxdcpmFgsBD0UFAM8IxJenV46Xs0wn6ykXMJ+GtzaN0G3+xpWPTYRXKp6tzuWWxTMLxE'
    'VhnZqyPmTKR7ZWBPnVehonwURCtz6Xrg98OFoNs126aD9sBkXRhmlshjCGkOg+RAVZn8gbaF8fvMZYE6GtBGd5LRMKM6Pg0wSA5qr1wZ4FupKFBHY2nbxhLZ'
    'xqqzjVVLY2vbxhbZxq6zjV1L47RBE+/KyXDyXWOlt9rTDAbNgGjoX1QbZxhYkRDz4DXug7l+HBaOPDO9ZqHZYM9/+jCMeujwE2MBvVurNx/ilZzHk6+u8iZ8'
    'nux8+0yiHX3ox37hHGGr6WWWABOsj38UQunlcA1Pi/04PLHJmw37cevNtfQVT/vg0C/s4SOLC+3kJ5/MwlvGV3d1O/NBvprboQe3NCxyLITLRsXtk79vf31y'
    '6+V14qxHn2+9uli6rK4V6GsFfK1AUWtvIQryB1/Npkm1ejytyaOTye8voIadq0eLapnrinoLD/wci94rHb07jFIoio93gjruXytrvX9NTd9fO/NhN4gLz/gc'
    'ejpxw05v1WNHV71gBU9K332UPD6+9fJNcus8o714XYlhvx/5ebNl035XaurSUThQFh3D8/XX2+snmBImV5QUfugX79dm6lPpwBt4E+X7I1dkit6HHtsjRzr2'
    '4hAaLHcamx4zlKprtpqlirT18lry5DXrNMXLWoqBvmLAVwwUFf9HuOz3CkGiVVbLmHe0cXe0+YS92eyahkKgqRBwFKrfYT9YK9RXupsmq0CWU1Z49mZy56ey'
    'RnJRTeU+f1DcRmM57C26jIsgYfwi1a3N66M3l1jjZtfUFQMtxSBXDDiKVY28L4CjwkI1osdSC0p1X7AQkXfHvnmd/F665eyahmagpRnkmgFHc+WeDwQR3VZR'
    'jEroD7O9FCwXjzTIolO2VCd/uROSN4g8Avjx2fCze/9+fdYYPnywfev01suHTHy8dXr71yejK19CueT2T1VziKFABQo0i1QuG0pwlirXt2pcGsayylwWXRqT'
    'ctlumcuqcp1T47LUueyKvehhZpm9zDKXXeU6r8Zlq3M5FS6LKcfSc3qcpcp1QY3LkXLl7va+3+uZ7X5cImsAhowdcaAsBs2CT8O7jAahV74cnX9BqnYx1FYS'
    '1blAhcstWYwNgDiPBAzIwIAGmFUBy1shXiOE80jALBmYpQFmc8BMxmJWqwxmS8BsGZitAdaeC+IIJTBswJH1iVA+o5AP8Z1/AZ3A2L77LHl8s+QBWy/PDZ/d'
    'z/B04Mp+mfVheE0OxsrckhLJfVKfaLUTt9/rFE8ibDgME7vMATPBPAbKg4LFy7vJk/Xk4YNcebFdrKZitMWu3zuM0fDQeW1xjVzJ+wHAJK0xoJsWLY9tjcM4'
    'DhaMNZgrRt2B0dVjw+/fDO+cGZ18UAoLbIpUfd4ZMOnJv2ajRXfNuiL1oKweCNUDuXqrUF9N5nfJy4vqrbJ6S6ie+Pd+v9eJfVwB0I7lQX9+2Y9W/XiQbxVu'
    'ENub9LVFpf2q+5fDg0FkLHbiuNNb6uNB2r+2z/2c3MEv+Tvz0+j8TfLCv/y6QHHQNsmkKLMbM10UzFQ8Im9QeTQb/+LU8Ndfko0Lyca99HJJP1dEjgLKKECO'
    'AvgooB4F8FA+mqoMzy36MiGLnU7/MOx08YlbOw9+Ht56XlJHL3IUQP8N2sH8SuFAxCbdn9xMFxy7Frs/GWYxcBak7sImPeP0119Gr1+W9ZZSRQCFBZZmfqR6'
    'i24CdUFVP11hSZZOitSXU3nqYdnFzPS5nR9UAwvaY1qGAz6eNR/+cgm/i/RJSd/o6o8wKZ1XK2gibjUXRzDWDnpLdGNwXtHTneko3FqcswtpLf+fL4/jtdvH'
    '6PFlBdVcETUKbh3nEYB6AqBLgB+Ht7WsQRb95Z6fvLgrcHiTeV6+dzwsFfMUkACDBBoCK+kjkYfu6kx0xWEBav1ZHRR+olqGWg7X0MTSStwJe/24uH8ePTEr'
    'XueEbbN6mDIqkb7fXerPhdkuelJK6aw0pNtAHrZ9/+H2/RNMQRYnrkVkDn4wxgVzChsqWDCHLAQucpFLMqyyRIHqPXT8QrwcrOCWHd+A6bTzq/m5gU7BWFbF'
    'WKZjfBAsRp2lIPJjfPJcpw9b+k+Neb8fpNaDQsmxF9uX1ncun0hOXKJPozk25AhKmdG5gvhq8ZRVsvjeLCyKrByWPRt1FtDripeD7mLhxGyk+/yvw9tX+HhU'
    'JDn2SgoGaowJeMYEKsYEqsYEusa0apgtHrOlwmypMlv1zHuDuaDXx28oICWeerrTaK+29weduHBYolM4X7LSWDgNY9XYD4dQvU9p+cMr6NUB139AR9Ne39z+'
    '5R5tQ6r1gC+qyBnqcoYVzho2VR6HZ7f0mSqPx6nYzVG3mzO23Rye3eo5wwpnDZsiD9dsDXExVqymbrSxbebwq1pDzhiWGeVcVRb0mPuTT+Dg/XDQhZ3g97pB'
    'Z4H0DtI/2x8wgZpOdKTz98w8cprFwFnQuO3W7e3bR7nRGSah1xmz0UJMs99fWQnz0XPxJVse+1RvJaQvhj96qqqVXq+oxJrQ+zx8dA5w3oFpY719Tt+odGIJ'
    '7e9AcT9tQlH3R4BRStfAwVc4tcPk967xNxSAhqc/H/20KQai6RWg91FlxWeQZ2/cQAntffBHP3/nhW3T0wvTt+eWV1QYJAMqod+ewf7N8P6t5PU6p5yKqco0'
    'H5TPSEfLlazCUc5NqwKU50FQT9d3bn8thCqmqkCVrOMUGo8WO92C5Mgblp7A8bvIHkpKP5AfFM90rowoDFcN+DHuoK5tZgHRvVcBiKfvQvMFn67twmMJGx9v'
    'X6qjnPPzUQYjz4Bep4zGCTeeFy5WQTgytVBOBcqRQzkcqMJVMVVRqA4LlG0FamwFeLYqXJVgAXVrWWUsqwbL4mJZKlhWPRas48hNoSaMiD6YbVzRyi8apu+U'
    'sVtlHzcNXM9Qe/TLveTckeHX36KOKvZjgyZyGiixrC6rk1c8oMLqyFgdDVZHmxUUpkpV7ApkdgUadgX6drUahXV8CqyWjNXSYLX0WEG5vtKHuORJm0kOUWVo'
    'gazGAo0aC/RrLCjXWDVaR0braNA62rS8OutKWIHMskDDskDfssU6m76M0naBhNaS0VoatJJaO0li+aRu+z3Jtt+TWSsoCf48oVosvRZ8km3BJ1Va8En1FjzD'
    '0mzBJ9kWfFKlBZ9Ub8EzLM0WfJJtwSdVWvBJ9RZ8suAJk1n0nuS14PThuW1Wo/ekrAWf1GjBJ2XxUMhabcHlrI6M1dFgdbRZOdFQygpkdgUadgX6duW04Ja4'
    'BZ+UteCTGi34pDQWclhBub7aRVb2uSmJ25Oy9ntSo/3Wrq+gXF+bCqyOjNXRYHW0WcX1lc8KZHYFGnYF+nZl6qtXz2rJWC0NVkl9nSJRfEq37Z5i2+4plbZ7'
    'Sr3tzrH02u4ptu2eUmm7p9Tb7gyrTNWooeJCqTDVIxUq21QWHKckQ1yvWQ2OU7IGckqjgZySBRwhq3CI23K4rI6M1dFgdbRZndysJVTAQ5WRaoDqcYJy+dvF'
    'YU2rGmumZO3NlEZ7o138oFz8DZsZL7LvJsloHRmto0Grb9hiBWhaFNYVVAEgqQJAvQoAaRWYJlFmWjeGT7MxfFolhk+rx/AcSy+GT7MxfFolhk+rx/AMSy+G'
    'TxtcKBWmeqRCVZvOYs20ZgyflsXwaY0YPi1zYiGrVgyflsXwaY0YPi1zYRGrVgyfNmSkGqB6nKBc/nUxfFoWw6c1Yrh28YNy8SvE8GlZDJ/WiOHaFQCUKoBC'
    'DJ82ZKwaqGLSGRJlZnRj+Awbw2dUYviMegzPsfRi+Awbw2dUYviMegzPsPRi+IzBhVJhqkcqVLWZLNbMSCaqeDF8RhbDZzRi+IzMiYWswokqXgyfkcXwGY0Y'
    'PiNzYRFrNYZLzSoj1QDV4wTS8ufE8BlZDJ/RiOHaxQ/kxc9FdWSojgaq2KqzxHFnVcJiYUENysIGxlmVwDirHhhzsPrAWAFzuGCOCpijDKb5eGGWfbwwq/J4'
    'YVb98UKGpfl4YZZ9vDCr8nhhVv3xQoal15DMGtwiVCnB+gIseOdsFvBmC4Ek+7cW9NDLv7MwNytrPWY1Wo9ZWfgQAjoqgI4M0NEAdLQBxXPFvOZtVvZsY1bj'
    '2casbK5YxCp+tsFntWSslgarpc8qboq5qLIaoFEB9MofMB6k0BTPypriWY2mWNuXAONLCk3xrKwpntVoirW9Csi9iocKZFYFGlYF+lZlnKpZi2rJUC0NVIlP'
    '7SYNym79Ds5utoOzW6WDs1u9g5OB1beMZS6Hh+UoUNW2jbsLBbs7i0C7VdrG3bK2cbdG27hb5s8iQEeBz5HgOep0jhYcYKzXgK0LfTjt0lOvAGdZ0W5ZbNyt'
    'ERu1bQmKtkSTNsyj9CZo8WAdCaujjio27B5S8/foTt7sYV14j4oL71F34QxLr3O7h3HgPQoOvEfZgfcUynRP5h972CpIj1agL2d37WonYo/MmfdoOPMeWQUU'
    'wRYrYHoUAWV1eKyOBNVRJ3W0QEHZqvRgFssmK/mbDc5E5x6ZY+/RcGxtu4KSXR3akwCFfRgVWEfC6qijsob9OOjE6FUpncU42zxjkZ2nxb1MqWdb/E2nJIcR'
    'BWGXbqChV4SbTdP0G8/TN5aLgBwBkCMEcipATg2QowEE+BYCYguBioVAjYWAjoUcAjNNNqaWd+yZ5JTSRnlDHPruv81F/mH6si56iVSa5OmF0Z0N0eY4npyc'
    'j2OvhrgAK+VXU3z80lsLo7gf+0Ecp6e7zA76/Tm/210MutkJO40W1t1s0E38pcPLwjBGOYy1Tjy/jNzv+bPRN18k1zaYA3+yi1hx7C/Eq+Fcp9vx6TkXu+YW'
    '4ZcwB31kuwKt6quoiHh2yAd98dYNqOF3erjInYs7X9zfvruefPUFOmijJCCnYN5iZtl0y5dtCjnoG8zo28nEGGUBAcak31tpF97NClo06JENikz7h2QNnxx0'
    'khx/ZvhVrVmKTN1c6WBBNFinL+FiTw7GCudyhXNChXNShfO5Qq+ZH6aGTnEGFX3zub55ob55qb7i0YWMPtttVvQt5PoWhPoWpPoCtk9QUFfRFuTaAqG2QKpt'
    'Ma8tdvH9rZ5VrS2LubpFobpFqbqlLKQXTodAZyBXlC3lypaEypakygonxzvF9zdUq8lyrmxZqGxZqGzQP4heNLTsD/pm1oji3qdF90y7bL8D5sBHSKAjQZH/'
    'f3Z5+83drY2H5Eivku8XEhUAQG5hfKSYRU+zaLHbOgoEgCEAMgKgQpAe72VjzVA/PlYLTZQ4AgKLIbBkBJaIYNZfjiJ/AX79CnvOKj36ya3ud53szH863w0M'
    'mge1Qcf/iY6Ye3M3OXIN/hx+f5RXIlwpFaz83LUWPee81XDquACfCyhxgRou1Ir3FrI9urDI8FZ6h57wWSm0/XH4D79n9HxjJez6HLLbV3jlx5USkJF3IwWs'
    '72ZRkN06Td6MFGRvReKFwSwF6fswCtbW0k7LXnTGQVTqNOFOncX2mvpxB7+2cvjDY9QHKvRP0DlgPzyufvVHyKrdNvv6R8tMjyWljtlkdkKQPMVXPw4vnRr+'
    '+BopKJ41WLwuUsy8ztGkZ2XDaGuD7OVpZb3FFznyFRevVxQfPhh0un4wWOwstZeCpaBHP2Q1C580aBUPhckI4siHX2R0jDg0VsOFvh9HqG8JR3bwd6/TWyK7'
    '4tdPJ9+cHX71XYWrcL2GC1b5tGa5pNUho50yEHrrQmxQri4pfaqHY5fCdaT/PwPot8vwqzq9qAONOqCnJ+xaXQu62R9telRl3mEkIcpxCRBT0XEOg+bAB1Lf'
    'StZfJGe+23r5GaqGR85tv3icVfnRo8+G350bbfwwerU5OqIFhcxVoLImvCKVM+FWqdIsGdbWxumd42eqWNBQo6vrali7g0UYoYLeYfJyGDyeyKO6R0+xIwOw'
    'pl06Xco0kjNPdy4/QCbavFQFqUhok7Qn/cGqOs7+OApX8fDdNEYXLg+/XB9+f3Z47T56sY8IkCOnjwnj60AH0x9QyuHLU8NXN2Rkya0buJEZiwyoQgFjdPfI'
    '8OEPO59dgS2I2F5cOV0qS5XKQkEyef1YzFOS0CWxVUlsY3vzxujVQ6gKAiRHT8BQVMdWm0eT1lQtTRMYUCE6kuiH70dPXgoJ+XK6VKqlaVpU2/DayZ2r/xRT'
    'ceV0qVRL1rSRtuGrs2KekoQuiaNK4hjJm3PJ5hfb37wZ3Xwm5uHK6VK5qlQu1Ta693j45BcxFVdOk6rwwENOBRrG6NRDVCwinrKELolqIwjM7I3cdyHD6PWD'
    '5Pi6mEoirUuo6nfAoiUzvPgGvdBJyMaV06VS9Ttg89o3DpX9B7SDQNUHgUO7nxBDjFQV0uSxVGuXBXsIz+6juxd1scoSMhI0EFtbDPtx+VPhnPJmRlM6POqD'
    'YLEbzMdhZKyF+Eiv7Yd30cz5zadVqjxJhvMB+pBbxVLteFqob3T1F3Rs/evvULMqsI1ATgvJrRzjQpGaHovkGkQJ6hhtHhfVHYGcHlLbn5vroKHfgjrcQhT8'
    'A4/u0Ac4tN1+8zPhkJFy5LRIm6p8TSM5cg32KqlpMIkYTCKthecxb7xM4VwWzTOSx79BX1dDk0jroBXiVUuIBsPQ1sYdWI+SR0d2rl9OTm8IuYSiWlCuCpRb'
    '1jR6dW54/aYYTZ5BB9BqKBSo1TB2fvpu57ObydGfca/8x2T9tpBOJq2FZqqgwc7B5k9QGaGoQ5NIa6HZKmg2Y4eaMpVJa6G5KmguY4c6NIm0DpqjUtfQEayw'
    '8dnYGD3YRMH+4tmdBz+PNjaFdDUZtACbKoBNY/jwDkTYenkGuqCYiysnw0mvd3p9fEyl20BHjjqNRvtddCWbG2wUjsok2xAzuiyL8bd+HIUHYOOVX0Kvqjx6'
    'P7n2JHn5uApckfvXVS3a/oqPXu8250cMrjPRariFlRvMA648j4Hz4PNwUVnCxgr2YHOQam+JKyblDSO6PCEvcdBQ7ORCQWN05/X2owei8q5I6LPw24rS269d'
    'gzynSI6dSV5/JqbhyukzFdp7UHQJttpBOTrHtfX6imRkIpDTx2r9pdhwScmQqLFz5Fc09XYR9TPEcCLRsfhMdT6TKoV9RzjShd1HKaJIegxKVUQjVVlHxxXU'
    'BjPNvwDF4sWianRCUX0++y+mKh8SVat+QtFx+IA6H1DnA38Qn6MI56DlR6OvH4uZShLaKAAIirLStBJRY+f692iId+v0zoPnQiyh6Dh8QJ0PEKWwctfy8UX1'
    '+Wy1ogS2ATu2cNQCo/7op8tiMq6cNpYN6ntyUIj2NrZenhudFz7wEsjpM1kqTBZtIIlGMRNXTpvJbaoVn9tM1W1ehaMmIRZfThurCdSwmumjteTqDVno58vp'
    'Y9nManM5mk2XmaO/htc+I4O7ncvf4MtiUrHwOLiWOq3FhbU0WK23RPUV/AOD+pQ0Ob2R3LypwyvNMR71nCr1nJRaPgZXzDfOHTjqVcThVhFHo4o4b2VsVx3V'
    '5aK6GqjuW6F66qgeF9XTQPXeAtVV5HTTwP78qGyAx5fTx1Jsl5ppe5PcuZfcOAU11vHJM2iDqpYzLKKiXWq8XSatj2gpIqZdiq2XvwwvPU8XaooQJdL6iIq1'
    '0EtrVx0cV+7vf///z+KPXw=='
)

_CATALOG_CACHE: Dict[str, Tuple[Tuple[float, int], Dict[str, Any]]] = {}
_BUILTIN_ROWS_CACHE: Optional[List[Dict[str, Any]]] = None
_BUILTIN_UI_MAP_CACHE: Optional[Dict[Tuple[str, str, str], Tuple[str, str]]] = None
_BUILTIN_CATALOG_CACHE: Optional[Dict[str, Any]] = None


def _parse_float(raw: Any) -> Optional[float]:
    try:
        val = float(raw)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def _decode_builtin_rows() -> List[Dict[str, Any]]:
    global _BUILTIN_ROWS_CACHE, _BUILTIN_UI_MAP_CACHE
    if _BUILTIN_ROWS_CACHE is not None:
        return _BUILTIN_ROWS_CACHE
    raw = zlib.decompress(base64.b64decode(_BUILTIN_CATALOG_ZLIB_B64.encode("ascii")))
    rows: List[Dict[str, Any]] = []
    ui_map: Dict[Tuple[str, str, str], Tuple[str, str]] = {}
    for cat, sub, fname, dx_s, dy_s, dz_s, dsrc, nmain, ui_cat, ui_name in json.loads(raw.decode("utf-8")):
        row = {
            "category": str(cat), "subcategory": str(sub), "file": str(fname),
            "dim_x_m": _parse_float(dx_s), "dim_y_m": _parse_float(dy_s), "dim_z_m": _parse_float(dz_s),
            "dim_source": str(dsrc), "name_main": str(nmain),
            "ui_category": str(ui_cat), "ui_name": str(ui_name),
        }
        rows.append(row)
        ui_map[(row["category"], row["subcategory"], row["file"])] = (row["ui_category"], row["ui_name"])
    _BUILTIN_ROWS_CACHE = rows
    _BUILTIN_UI_MAP_CACHE = ui_map
    return rows


def _fallback_ui_identity(category: str, subcategory: str, file_name: str, name_main: str) -> Tuple[str, str]:
    if _BUILTIN_UI_MAP_CACHE is None:
        _decode_builtin_rows()
    assert _BUILTIN_UI_MAP_CACHE is not None
    hit = _BUILTIN_UI_MAP_CACHE.get((category, subcategory, file_name))
    if hit is not None:
        return hit
    if category == "Buerozubehoer":
        ui_cat = "办公家具"
    elif category == "Moebel":
        home = subcategory in ("Betten", "Polstermoebel") or subcategory.startswith("Designklassiker\\Le Corbusier")
        ui_cat = "家居家具" if home else "办公家具"
    elif category == "Sanitaer":
        ui_cat = "卫生间"
    elif category == "Shop":
        ui_cat = "店面設計"
    elif category in ("Gebaeude", "Stadtmobiliar"):
        ui_cat = "外部規劃"
    elif category in ("Verkehrseinrichtungen", "Fahrzeuge"):
        ui_cat = "道路規劃"
    else:
        ui_cat = "其他"
    nm = name_main.strip()
    ui_name = (nm.rsplit("/", 1)[-1].strip() if "/" in nm else nm) or (Path(file_name).stem if file_name else "")
    return ui_cat, ui_name


def _indoor_item(row: Dict[str, Any], dx: float, dy: float, dz: float, ui_cat: str, ui_name: str) -> Dict[str, Any]:
    geom = get_m3d_geom(row["category"], row["subcategory"], row["file"])
    if geom is not None:
        dx, dy, dz = geom[0], geom[1], geom[2]
        pivot_fx, pivot_fy, min_z_m = geom[3], geom[4], geom[5]
    else:
        pivot_fx, pivot_fy, min_z_m = 0.0, 0.0, 0.0
    return {
        "category": row["category"], "subcategory": row["subcategory"], "file": row["file"],
        "name_main": row["name_main"], "ui_category": ui_cat, "ui_name": ui_name,
        "dim_x_m": dx, "dim_y_m": dy, "dim_z_m": dz, "long_m": max(dx, dy), "short_m": min(dx, dy),
        "pivot_fx": pivot_fx, "pivot_fy": pivot_fy, "min_z_m": min_z_m,
    }


def load_all_catalog_entries() -> List[Dict[str, Any]]:
    """返回内置 494 条 DIALux 对象目录全量清单（只读副本）。"""
    return [dict(r) for r in _decode_builtin_rows()]


def load_builtin_catalog() -> Dict[str, Any]:
    """加载内置压缩 494 条家具目录（打包版离线零外部依赖）。"""
    global _BUILTIN_CATALOG_CACHE
    if _BUILTIN_CATALOG_CACHE is not None:
        return _BUILTIN_CATALOG_CACHE
    rows = _decode_builtin_rows()
    items = [
        _indoor_item(r, r["dim_x_m"], r["dim_y_m"], r["dim_z_m"], r["ui_category"], r["ui_name"])
        for r in rows
        if r["category"] in _INDOOR_CATEGORIES
        and r["dim_source"] == "parsed"
        and r["dim_x_m"] is not None and r["dim_y_m"] is not None and r["dim_z_m"] is not None
    ]
    _BUILTIN_CATALOG_CACHE = {
        "catalog_found": True,
        "catalog_source": "builtin",
        "catalog_path": None,
        "catalog_sha256": BUILTIN_CATALOG_SHA256,
        "total_rows": len(rows),
        "indoor_parsed_rows": len(items),
        "items": items,
    }
    return _BUILTIN_CATALOG_CACHE


def resolve_catalog_path(explicit: Optional[str | Path] = None) -> Optional[Path]:
    """按显式路径 → 环境变量 → 外置目录仓定位 494 条家具清单 CSV；找不到返回 None。"""
    candidates: List[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_p = os.environ.get("GUANGSHU_FURNITURE_CATALOG", "").strip()
    if env_p:
        candidates.append(Path(env_p).expanduser())
    candidates.append(Path(r"D:\dev\dialux-furniture-catalog") / CATALOG_FILENAME)
    candidates.append(Path(r"D:\光枢\01_代码与主仓\家具目录_dialux-furniture-catalog") / CATALOG_FILENAME)
    for parent in Path(__file__).resolve().parents:
        cand = parent / "dialux-furniture-catalog" / CATALOG_FILENAME
        if cand not in candidates:
            candidates.append(cand)
        if parent.name.lower() == "dev":
            break
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _empty_catalog() -> Dict[str, Any]:
    return {
        "catalog_found": False, "catalog_source": "geometry_heuristic",
        "catalog_path": None, "catalog_sha256": None,
        "total_rows": 0, "indoor_parsed_rows": 0, "items": [],
    }


def load_furniture_catalog(
    explicit: Optional[str | Path] = None,
    *,
    allow_builtin: bool = True,
) -> Dict[str, Any]:
    """加载家具目录（只读）：显式路径缺失时诚实回落启发式；未指定路径且无外置 CSV 时回落内置 494 条清单。"""
    if explicit is not None and str(explicit).strip():
        p = Path(explicit).expanduser()
        if not p.is_file():
            return _empty_catalog()
        path = p
    else:
        path = resolve_catalog_path()
        if path is None:
            return load_builtin_catalog() if allow_builtin else _empty_catalog()

    st = path.stat()
    sig = (st.st_mtime, st.st_size)
    key = str(path.resolve())
    cached = _CATALOG_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        return cached[1]

    raw_bytes = path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    total_rows = 0
    items: List[Dict[str, Any]] = []
    for row in csv.DictReader(raw_bytes.decode("utf-8-sig", errors="replace").splitlines()):
        total_rows += 1
        cat = str(row.get("category") or "").strip()
        if cat not in _INDOOR_CATEGORIES or str(row.get("dim_source") or "").strip() != "parsed":
            continue
        dx, dy, dz = _parse_float(row.get("dim_x_m")), _parse_float(row.get("dim_y_m")), _parse_float(row.get("dim_z_m"))
        if dx is None or dy is None or dz is None:
            continue
        sub = str(row.get("subcategory") or "").strip()
        fname = str(row.get("file") or "").strip()
        nmain = str(row.get("name_main") or "").strip()
        ui_cat = str(row.get("ui_category") or "").strip()
        ui_name = str(row.get("ui_name") or "").strip()
        if not ui_cat or not ui_name:
            fb_cat, fb_name = _fallback_ui_identity(cat, sub, fname, nmain)
            ui_cat, ui_name = ui_cat or fb_cat, ui_name or fb_name
        items.append(_indoor_item(
            {"category": cat, "subcategory": sub, "file": fname, "name_main": nmain},
            dx, dy, dz, ui_cat, ui_name,
        ))

    payload = {
        "catalog_found": True, "catalog_source": "csv",
        "catalog_path": str(path), "catalog_sha256": sha256,
        "total_rows": total_rows, "indoor_parsed_rows": len(items), "items": items,
    }
    _CATALOG_CACHE[key] = (sig, payload)
    return payload


def _bbox_from_item(item: Dict[str, Any]) -> Tuple[float, float, float, float]:
    bbox = item.get("bbox")
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    poly = item.get("polygon") or []
    if len(poly) >= 3:
        xs = [float(p[0]) for p in poly]
        ys = [float(p[1]) for p in poly]
        return (min(xs), min(ys), max(xs), max(ys))
    raise ValueError(f"家具记录缺少有效 bbox/polygon：{item.get('id')!r}")


def _infer_category(
    item: Dict[str, Any],
    long_side: float,
    short_side: float,
    exclude_reason: Optional[str] = None,
) -> str:
    hint = " ".join(str(item.get(k) or "") for k in ("kind", "name", "id", "source_layer", "source_entity")).lower()
    reason = str(exclude_reason or "").lower()

    if any(w in hint for w in ("whiteboard", "白板", "board")) or ("白板" in reason and short_side <= 0.25):
        return "whiteboard"
    if short_side <= 0.15 and long_side >= 0.80:
        return "whiteboard"
    if any(w in hint for w in ("cabinet", "shelf", "rack", "柜", "架", "schrank", "regal")) or "柜/架" in reason:
        return "cabinet"
    if any(w in hint for w in ("chair", "stool", "椅", "凳", "stuhl")):
        return "chair"
    if any(w in hint for w in ("sofa", "couch", "沙发")):
        return "sofa"
    if any(w in hint for w in ("bed", "床", "bett")):
        return "bed"

    aspect = long_side / max(short_side, 1e-3)
    if 0.22 <= short_side <= 0.56 and aspect >= 2.2:
        return "cabinet"
    if long_side <= 0.72 and short_side <= 0.72 and (long_side * short_side) <= 0.50:
        return "chair"
    return "table"


def _clamp(val: float, bounds: Tuple[float, float]) -> float:
    return max(bounds[0], min(bounds[1], val))


def _valid_3ds_path(candidate: Optional[str | Path]) -> Optional[str]:
    if candidate is None:
        return None
    raw = str(candidate).strip()
    if not raw or not raw.lower().endswith(".3ds"):
        return None
    try:
        p = Path(raw).expanduser()
        return str(p.resolve()) if p.is_file() else None
    except OSError:
        return None


def _resolve_model_3ds_path(
    item: Dict[str, Any],
    *,
    category: str,
    explicit_path: Optional[str | Path] = None,
    model_dir: Optional[str | Path] = None,
    model_map: Optional[Dict[str, str | Path]] = None,
    short_id: str = "",
) -> Optional[str]:
    for cand in (explicit_path, item.get("model_3ds_path"), item.get("model_path")):
        hit = _valid_3ds_path(cand)
        if hit is not None:
            return hit
    fid = str(item.get("id") or item.get("source_entity") or "").strip()
    keys = [k for k in (fid, f"T{short_id}" if short_id else "", short_id, category) if k]
    if model_map:
        for key in keys:
            if key in model_map:
                hit = _valid_3ds_path(model_map[key])
                if hit is not None:
                    return hit
    if model_dir:
        base = Path(model_dir).expanduser()
        if base.is_dir():
            for stem in keys:
                hit = _valid_3ds_path(base / f"{stem}.3ds")
                if hit is not None:
                    return hit
    return None


def _compute_rotation_and_dims(
    item: Dict[str, Any],
    w: float,
    length: float,
    height_m: float,
    best: Optional[Dict[str, Any]],
    category: str = "",
) -> Tuple[float, List[float]]:
    explicit_rot: Optional[float] = None
    for k in ("rotation_z_deg", "rotation_deg", "angle_deg"):
        if item.get(k) is not None:
            try:
                explicit_rot = round(float(item[k]) % 360.0, 2)
                break
            except (TypeError, ValueError):
                continue

    if explicit_rot is not None:
        rot_z = explicit_rot
        # Only align 90° local axes for symmetric tables at orthogonal angles;
        # never mutate explicit facing direction for directional furniture or non-90° angles.
        if best is not None and category == "table" and min(rot_z % 90.0, 90.0 - (rot_z % 90.0)) < 1e-3:
            cat_dx, cat_dy = float(best["dim_x_m"]), float(best["dim_y_m"])
            lx, ly = (length, w) if 45.0 <= (rot_z % 180.0) <= 135.0 else (w, length)
            cat_sq = abs(cat_dx - cat_dy) / max(cat_dx, cat_dy, 1e-3) < 0.08
            ir_sq = abs(lx - ly) / max(lx, ly, 1e-3) < 0.08
            if not cat_sq and not ir_sq and (lx > ly) != (cat_dx > cat_dy):
                rot_z = round((rot_z + 90.0) % 360.0, 2)
    elif best is not None:
        cat_dx, cat_dy = float(best["dim_x_m"]), float(best["dim_y_m"])
        cat_sq = abs(cat_dx - cat_dy) / max(cat_dx, cat_dy, 1e-3) < 0.08
        ir_sq = abs(w - length) / max(w, length, 1e-3) < 0.08
        rot_z = 90.0 if (not cat_sq and not ir_sq and (w > length) != (cat_dx > cat_dy)) else 0.0
    else:
        rot_z = 0.0

    mod180 = rot_z % 180.0
    target_dims = (
        [round(length, 3), round(w, 3), height_m]
        if 45.0 <= mod180 <= 135.0
        else [round(w, 3), round(length, 3), height_m]
    )
    return rot_z, target_dims


def match_furniture_item(
    item: Dict[str, Any],
    catalog: Dict[str, Any],
    *,
    exclude_reason: Optional[str] = None,
    model_3ds_path: Optional[str | Path] = None,
    max_tier_b_score: float = TIER_B_MAX_SCORE,
    room_polygon: Optional[List[List[float]]] = None,
) -> Dict[str, Any]:
    """按类别先验 + 旋转无关包围盒最近邻，匹配家具库条目并生成三档落位计划（B → A → Cuboid）。"""
    x0, y0, x1, y1 = _bbox_from_item(item)
    w, length = max(0.05, round(x1 - x0, 4)), max(0.05, round(y1 - y0, 4))
    long_side, short_side = max(w, length), min(w, length)

    category = _infer_category(item, long_side, short_side, exclude_reason=exclude_reason)
    spec = _CATEGORY_SPECS.get(category, _CATEGORY_SPECS["table"])
    preferred_subs = set(spec["subcategories"])
    label_low = f"{item.get('name', '')} {item.get('id', '')}".lower()
    if any(kw in label_low for kw in ("werkbank", "工作台", "实验台", "钳台")):
        preferred_subs.add("Werkbaenke")
    pool = list(catalog.get("items") or []) if category != "whiteboard" else []

    dims_in = item.get("dims_m")
    dims_z_val = dims_in[2] if (isinstance(dims_in, (list, tuple)) and len(dims_in) >= 3) else None
    explicit_h: Optional[float] = None
    for raw_h_val, from_dims in ((dims_z_val, True), (item.get("height_m"), False)):
        if raw_h_val is None:
            continue
        try:
            cand_h = float(raw_h_val)
        except (TypeError, ValueError):
            continue
        if 0.25 <= cand_h <= 2.40:
            if from_dims or bool(item.get("height_explicit")) or abs(cand_h - 0.75) > 0.05:
                explicit_h = cand_h
            break

    best: Optional[Dict[str, Any]] = None
    best_score = float("inf")
    if pool:
        sub_pool = [c for c in pool if c.get("subcategory") in preferred_subs] if preferred_subs else []
        for cand in (sub_pool or pool):
            d_long = abs(cand["long_m"] - long_side) / max(long_side, 0.30)
            d_short = abs(cand["short_m"] - short_side) / max(short_side, 0.30)
            d_h = (0.5 * abs(cand["dim_z_m"] - explicit_h) / max(explicit_h, 0.40)) if explicit_h is not None else 0.0
            score = d_long + d_short + d_h + (0.0 if cand.get("subcategory") in preferred_subs else 0.40)
            if score < best_score:
                best_score, best = score, cand

    cat_src = str(catalog.get("catalog_source") or "")
    if best is not None:
        height_m = round(explicit_h, 3) if explicit_h is not None else round(_clamp(float(best["dim_z_m"]), spec["clamp"]), 3)
        matched_file, matched_name, subcategory = best["file"], best["name_main"], best["subcategory"]
        catalog_dims = [best["dim_x_m"], best["dim_y_m"], best["dim_z_m"]]
        match_source = "builtin" if cat_src == "builtin" else "csv"
        score_out: Optional[float] = round(best_score, 4)
        ui_cat, ui_name = str(best.get("ui_category") or ""), str(best.get("ui_name") or "")
        if not ui_cat or not ui_name:
            ui_cat, ui_name = _fallback_ui_identity(str(best.get("category") or ""), subcategory, matched_file, matched_name)
    else:
        height_m = round(explicit_h, 3) if explicit_h is not None else float(spec["default_h"])
        matched_file = matched_name = subcategory = catalog_dims = score_out = None
        match_source = "heuristic"
        ui_cat = ui_name = ""

    resolved_3ds = _resolve_model_3ds_path(item, category=category, explicit_path=model_3ds_path)
    tier_b_viable = bool(best is not None and best_score <= max_tier_b_score and ui_cat and ui_name)
    catalog_entry: Optional[Dict[str, Any]] = (
        {
            "ui_category": ui_cat, "ui_name": ui_name, "search_query": ui_name,
            "csv_category": str(best["category"]), "csv_subcategory": subcategory or "",
            "file": matched_file or "", "dims_m": catalog_dims,
        }
        if tier_b_viable and best is not None else None
    )

    prefer_3ds = bool(item.get("prefer_3ds")) and resolved_3ds is not None
    fallback_chain: List[str] = []
    if prefer_3ds:
        fallback_chain.append(TIER_A)
        if tier_b_viable:
            fallback_chain.append(TIER_B)
    else:
        if tier_b_viable:
            fallback_chain.append(TIER_B)
        if resolved_3ds is not None:
            fallback_chain.append(TIER_A)
    fallback_chain.append(TIER_CUBOID)

    tier = fallback_chain[0]
    has_explicit_rot = any(item.get(k) is not None for k in ("rotation_z_deg", "rotation_deg", "angle_deg"))
    rot_z, target_dims = _compute_rotation_and_dims(item, w, length, height_m, best if tier == TIER_B else None, category=category)
    if (
        tier == TIER_B
        and best is not None
        and not has_explicit_rot
        and category == "cabinet"
        and best.get("subcategory") in ("Regale", "Schraenke")
        and room_polygon
    ):
        rot_z = wall_facing_rotation_z(x0, y0, x1, y1, room_polygon, rot_z)
        mod180 = rot_z % 180.0
        target_dims = (
            [round(length, 3), round(w, 3), height_m]
            if 45.0 <= mod180 <= 135.0
            else [round(w, 3), round(length, 3), height_m]
        )
    try:
        raw_z = item.get("base_z_m") if item.get("base_z_m") is not None else (item.get("base_z") or 0.0)
        base_z = float(raw_z)
    except (TypeError, ValueError):
        base_z = 0.0
    center_m = [round((x0 + x1) / 2.0, 4), round((y0 + y1) / 2.0, 4), round(base_z, 4)]
    pivot_fx = float(best.get("pivot_fx", 0.0)) if (tier == TIER_B and best is not None) else 0.0
    pivot_fy = float(best.get("pivot_fy", 0.0)) if (tier == TIER_B and best is not None) else 0.0
    placement_pos_m = compute_placement_pos(center_m, rot_z, target_dims, pivot_fx, pivot_fy)

    if tier == TIER_B and catalog_entry is not None:
        tier_reason = f"命中内置库 {catalog_entry['ui_category']}/{catalog_entry['ui_name']}"
    elif tier == TIER_A and resolved_3ds is not None:
        tier_reason = f"回退 .3ds 导入（{Path(resolved_3ds).name}）"
    elif category == "whiteboard":
        tier_reason = "白板无内置薄板件，回退 Cuboid"
    elif best is not None and best_score > max_tier_b_score:
        tier_reason = f"尺寸偏差偏大（score={round(best_score, 2)}），回退 Cuboid"
    else:
        tier_reason = "未命中目录与 .3ds，回退 Cuboid"

    return {
        "id": str(item.get("id") or item.get("source_entity") or "FURN"),
        "room_id": str(item.get("room_id") or ""),
        "bbox": [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)],
        "width_m": round(w, 3), "length_m": round(length, 3), "height_m": height_m,
        "category": category, "subcategory": subcategory,
        "matched_file": matched_file, "matched_name": matched_name,
        "catalog_dims_m": catalog_dims, "match_score": score_out,
        "match_source": match_source, "skip_calc_surface": category in ("cabinet", "whiteboard"),
        "tier": tier, "placement_mode": _TIER_TO_MODE[tier],
        "fallback_chain": fallback_chain, "catalog_entry": catalog_entry,
        "model_3ds_path": resolved_3ds, "center_m": center_m,
        "placement_pos_m": placement_pos_m,
        "pivot_frac_xy": [round(pivot_fx, 4), round(pivot_fy, 4)],
        "rotation_z_deg": rot_z, "target_dims_m": target_dims, "tier_reason": tier_reason,
    }


def _collect_ir_furniture(ir: Dict[str, Any]) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    from .plan_summary import _is_furniture_space, _main_room

    spaces = [sp for st in (ir.get("storeys") or []) for sp in (st.get("spaces") or []) if isinstance(sp, dict)]
    main_id = str(_main_room(ir).get("id") or "")
    if not main_id:
        real_rooms = [sp for sp in spaces if not _is_furniture_space(sp)]
        if real_rooms:
            main_id = str(real_rooms[0].get("id") or "")

    seen: set[str] = set()
    raw_items: List[Dict[str, Any]] = []
    for sp in spaces:
        if _is_furniture_space(sp):
            continue
        for furn in sp.get("furniture") or []:
            if not isinstance(furn, dict):
                continue
            fid = str(furn.get("id") or furn.get("source_entity") or "")
            if not fid or fid in seen:
                continue
            seen.add(fid)
            rec = dict(furn)
            if not rec.get("room_id"):
                rec["room_id"] = str(sp.get("id") or main_id)
            raw_items.append(rec)

    # 兼容仅存了 `家具_*` 伪空间的旧 IR
    for sp in spaces:
        name = str(sp.get("name") or "")
        if not name.startswith("家具_"):
            continue
        fid = str(sp.get("id") or name.removeprefix("家具_"))
        poly = sp.get("polygon") or []
        if not fid or fid in seen or len(poly) < 3:
            continue
        seen.add(fid)
        raw_items.append({"id": fid, "room_id": main_id, "polygon": poly, "name": name})

    return main_id, spaces, raw_items


def plan_furniture_from_ir(
    ir: Dict[str, Any],
    *,
    catalog_path: Optional[str | Path] = None,
    model_dir: Optional[str | Path] = None,
    model_map: Optional[Dict[str, str | Path]] = None,
    max_tier_b_score: float = TIER_B_MAX_SCORE,
) -> Dict[str, Any]:
    """根据 IR 家具几何与 494 条 DIALux 家具库清单生成三档装填方案（B → A → Cuboid）。"""
    from .plan_summary import _scoped_excludes, linearc_short

    catalog = load_furniture_catalog(catalog_path)
    main_id, spaces, raw_items = _collect_ir_furniture(ir)
    excl_set, non_desk = _scoped_excludes(spaces)
    poly_by_room = {str(sp.get("id") or ""): sp.get("polygon") for sp in spaces if sp.get("polygon")}

    matched: List[Dict[str, Any]] = []
    by_cat: Dict[str, int] = {}
    by_tier: Dict[str, int] = {TIER_B: 0, TIER_A: 0, TIER_CUBOID: 0}
    for raw in raw_items:
        short = linearc_short(raw.get("id") or raw.get("name"))
        reason = non_desk[short] if short in non_desk else ("柜/架（非桌面）" if short in excl_set else None)
        x0, y0, x1, y1 = _bbox_from_item(raw)
        inferred_cat = _infer_category(
            raw, max(abs(x1 - x0), abs(y1 - y0)), min(abs(x1 - x0), abs(y1 - y0)), exclude_reason=reason
        )
        m3ds = _resolve_model_3ds_path(
            raw, category=inferred_cat, model_dir=model_dir, model_map=model_map, short_id=short or ""
        )
        room_poly = poly_by_room.get(str(raw.get("room_id") or main_id))
        rec = match_furniture_item(
            raw, catalog, exclude_reason=reason, model_3ds_path=m3ds,
            max_tier_b_score=max_tier_b_score, room_polygon=room_poly,
        )
        if not rec["room_id"]:
            rec["room_id"] = main_id
        matched.append(rec)
        by_cat[rec["category"]] = by_cat.get(rec["category"], 0) + 1
        by_tier[rec["tier"]] = by_tier.get(rec["tier"], 0) + 1

    return {
        "ok": True, "schema_version": SCHEMA_VERSION, "room_id": main_id,
        "count": len(matched), "by_category": by_cat, "by_tier": by_tier,
        "catalog_found": catalog["catalog_found"], "catalog_source": catalog["catalog_source"],
        "catalog_path": catalog["catalog_path"], "catalog_sha256": catalog["catalog_sha256"],
        "catalog_total_rows": catalog["total_rows"], "catalog_parsed_rows": catalog["indoor_parsed_rows"],
        "items": matched,
    }
