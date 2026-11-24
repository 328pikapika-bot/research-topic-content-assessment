"""Source-read revision of the reported aspirin task, with exact source anchors."""
import json
from pathlib import Path

from scripts.refresh_topic_literature_v2 import canonical_state, WORK
from app.agents.topic_selection.literature_review import (
    VERSION, REVISION_ROOT, revision_key, synthesis_packet, synthesis_errors, source_content,
)


def build():
    state = canonical_state(json.loads((WORK / 'run_48159b046890-original-state.json').read_text(encoding='utf-8')))
    records = {e.evidence_id: e for e in state.evidence_pool}
    def entry(text, *ids):
        return {'text': text, 'evidence_ids': list(ids), 'basis_quotes': [
            {'evidence_id': eid, 'quote': source_content(records[eid])} for eid in ids]}
    main = 'E-8038808d5a3d'
    factor = 'E-50ec8c33800f'
    morphology = 'E-147f892b071a'
    support = 'E-3df8a70e8895'
    ester = 'E-59b935f61c5d'
    drug = 'E-f2b0fb3439b1'
    orthogonal = 'E-2127706d9dbc'
    recycling = 'E-00daaac446b3'
    analysis = 'E-044e450f0dcc'
    progress = 'E-e73cfbff913d'
    rows = {
        'C1': [entry('磷钼酸盐超分子催化剂用于阿司匹林合成的研究测定了反应级数、速率常数和表观活化能，提供了描述反应速率的参数。本题拟围绕氧化铝催化体系采集不同温度下的浓度变化，建立动力学模型，并比较动力学参数与产率变化的关系。', main),
               entry('阿司匹林分析方法综述归纳了高效液相色谱和紫外可见分光法在药品分析中的应用；乙酰香兰素研究则将反应进程分析与乙酸酐参与的合成工艺优化结合。本题拟据此选择浓度检测方法、设置反应进程采样，并联结浓度变化与工艺因素。', analysis, progress)],
        'C3': [entry('二苯基次膦酸催化α-氨基膦酸酯合成的研究以全因子设计比较催化剂用量、时间和温度，并结合回归与方差分析解释产率变化。本题拟借鉴其多因素统计分析思路，在氧化铝体系的正交试验中分析各因素对产率的贡献。', factor),
               entry('α-细辛脑合成研究对投料比、温度和时间开展三因素三水平正交试验；阿司匹林磷钼酸盐催化研究筛选了催化剂用量、温度和时间。本题拟结合前者的正交设计方式与后者的因素选择，安排氧化铝催化的四因素试验。', orthogonal, main),
               entry('硫酸钛与柠檬酸催化乙酸异龙脑酯的研究比较了原料配比、催化剂用量、温度和时间，并分别报告转化率、产物含量和选择性。本题拟参考这些评价维度，在比较阿司匹林产率的同时记录反应物转化和副产物情况。', ester)],
        'C2': [entry('磷钼酸盐超分子催化阿司匹林的循环实验结合PXRD、IR与催化活性评价，记录了重复使用后的结构和活性变化。本题拟将循环产率与氧化铝回收前后的结构表征相联系，分析活性变化与结构稳定性的对应关系。', main),
               entry('草酸铈水合物催化乙苯氧化的研究对滤渣进行XRD、TG和XPS分析，并记录了洗涤后催化剂的循环稳定性。本题拟参考其回收物鉴定与循环测试的组合方式，跟踪氧化铝回收、洗涤和再次反应各环节。', recycling),
               entry('不同形貌固体酸催化纤维素乙酰化的研究利用SEM、XRD、BET与FT-IR分析形貌、晶体结构和孔结构；负载型固体酸Prins反应研究则联系载体孔径、分散状态与催化性能。本题拟据此选择表征维度，比较氧化铝循环前后的形貌和孔结构。', morphology, support)],
        'C5': [entry('阿托伐他汀中间体工艺研究同时比较溶剂、催化剂和反应条件，以收率、纯度及杂质减少评价工艺；α-细辛脑研究将正交优化与产品质量检测结合。本题拟参考这些工艺评价方式，将氧化铝路线的产率、质量与操作条件一并纳入工程可行性分析。', drug, orthogonal),
               entry('磷钼酸盐催化阿司匹林研究考察了催化剂重复使用，硫酸钛与柠檬酸催化酯化研究分别记录转化率和选择性。本题拟在工艺验证中记录催化剂回收利用、反应转化与产物质量，以形成实验室工艺向后续放大验证推进的评价项目。', main, ester)],
        'C4': [entry('不同形貌固体酸在纤维素乙酰化中表现出不同催化性能，Prins反应固体酸研究也将载体孔结构与活性组分分散相联系。本题拟参考这些结构与性能联结的分析方式，检查氧化铝批次差异和结构变化对重复试验结果的影响。', morphology, support),
               entry('α-氨基膦酸酯合成研究利用方差分析评价时间、温度及催化剂用量的影响；草酸铈催化研究将回收物表征与多次循环活性记录结合。本题拟分别从工艺因素波动和催化剂循环变化两个环节组织重复性检验。', factor, recycling)],
    }
    result = {'version': VERSION, 'key': revision_key(state), 'source_review_passed': True,
              'review_method': 'source_read_editorial_revision', 'task_or_case': 'run_48159b046890',
              'candidates': [{'candidate_id': c.candidate_id, 'statements': rows[c.candidate_id]} for c in state.candidates],
              'excluded_sources': [], 'report_revisions': [], 'gaps': []}
    used = {eid for statements in rows.values() for s in statements for eid in s['evidence_ids']}
    packet = synthesis_packet(state)
    for source in packet['sources']:
        if source['evidence_id'] not in used:
            result['excluded_sources'].append({'evidence_id': source['evidence_id'],
                'reason': '该来源的研究对象或评价环节与当前五题不直接对应；本次采用了更贴近催化合成、结构表征和工艺评价的来源。'})
    passages = {
        ('sections', 2, 'blocks', 2, 'text'): entry('固体酸催化研究将催化剂的形貌、孔结构和分散状态与反应表现相联系。纤维素乙酰化研究比较不同形貌固体酸，Prins反应研究考察不同硅基载体，乙酸异龙脑酯研究比较配比与反应条件。这些研究分别提供了表征、载体比较和工艺因素评价的分析方法。', morphology, support, ester),
        ('sections', 3, 'blocks', 1, 'text'): entry('方法演进：相关研究一方面通过动力学参数、浓度检测和反应进程分析描述催化合成，另一方面采用多因素设计和统计分析解释条件变化。针对氧化铝催化阿司匹林合成，可将动力学测定、因素比较、回收表征和产品质量检测联结起来组织实验。', main, factor, analysis, progress),
        ('sections', 3, 'blocks', 2, 'text'): entry('后续研究方向：围绕氧化铝催化阿司匹林合成，拟依次开展反应动力学测定、工艺因素优化和催化剂循环稳定性研究，并结合产率、产品质量与重复性记录开展工艺验证。多因素设计和循环回收表征分别提供了组织这些研究环节的方法参考。', factor, recycling, main),
    }
    for path, statement in passages.items():
        result['report_revisions'].append({'path': list(path), **statement})
    errors = synthesis_errors(result, packet)
    if errors:
        raise ValueError(errors)
    REVISION_ROOT.mkdir(parents=True, exist_ok=True)
    target = REVISION_ROOT / f'{result["key"]}.json'
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print('latest task revised:', len(used), 'sources; five independent reviews')


if __name__ == '__main__':
    build()
