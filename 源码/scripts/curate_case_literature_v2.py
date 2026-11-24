"""Source-read Chinese reviews for the three published topic examples."""
import gzip
import json

from scripts.refresh_topic_literature_v2 import canonical_state
from app.services.public_cases import CASE_ROOT, CASE_SNAPSHOT_VERSION
from app.agents.topic_selection.literature_review import (
    VERSION, REVISION_ROOT, revision_key, source_content, synthesis_packet, synthesis_errors,
)

REVIEWS = {
    'topic-urban-heat-v2': {
        'C1': [
            ('Landsat 8产品验证研究利用黑河流域三个气象站的地面观测对卫星地表温度进行精度检验；柏林研究则将卫星地表温度与近地气温联系起来，比较土地覆盖、季节和昼夜差异。本题拟结合地面验证与分层比较，在长三角不同下垫面上分析两类温度的关联。', ['E-480ecc39d7ec', 'E-f0d416aa1189']),
            ('昆明遥感研究同时计算植被、水体和不透水面指数，发现它们与地表温度的相关性随季节而变化。本题拟将这些地表参数作为解释变量，检查土地覆盖差异对卫星温度与站点气温关联的影响。', ['E-9e1b8cd99907'])],
        'C2': [
            ('美国中西部城市的自行车移动观测研究发现树冠覆盖与白天气温呈非线性关系，并比较了不同空间尺度和昼夜结果。本题拟借鉴移动采样与多尺度比较，分析树冠结构和绿地连通性对应的热暴露变化。', ['E-1726a05ec743']),
            ('亚热带城市ENVI-met参数化研究在不同建筑密度与树冠覆盖组合下分析降温效率，观察到非线性变化。本题拟将覆盖度、建筑密度与实测温度联结，用模拟中的变量组织方式帮助设置阈值分析的分层条件。', ['E-2fe852e81b85'])],
        'C3': [
            ('魁北克热健康预警研究按气象同质区域分组，考虑死亡率趋势，并利用最高和最低温度的加权指标建立地区阈值。本题拟参考其区域分组、阈值校准及历史观测验证方式，比较预警模型迁移前后的表现。', ['E-068ce12dc1d5']),
            ('印度热浪监测框架使用百分位数和月平均超阈值指标组织空间监测，并结合时间预测。本题拟参考其指标构建方式，在长三角城市之间采用可比较的热浪指标，进一步分析本地校准对预警性能的影响。', ['E-b0ff1a91d613'])],
        'C4': [
            ('树冠移动观测研究在多个空间半径上比较地表覆盖与气温，显示降温幅度随分析尺度变化。本题拟将尺度作为可靠性检验因素，对相同实测数据采用不同空间窗口重复分析，比较阈值识别的稳定性。', ['E-1726a05ec743']),
            ('土地覆盖与温度关系研究区分季节、昼夜及地表类型，ENVI-met研究则比较不同建筑密度条件。本题拟参考这些分层维度，检查观测时段和环境条件变化是否影响树冠与热暴露关系的结论。', ['E-f0d416aa1189', 'E-2fe852e81b85'])],
        'C5': [
            ('德国两城市研究联结城市内外气象站数据，通过多元回归分析海拔、人口密度和土地利用与热分布的关系，并提出成本较低的街区热暴露评估方式。本题拟参考其数据组织和回归方法，在有限站点条件下建立可运行的基础模型。', ['E-2d4cf433a7a6']),
            ('魁北克预警方法面向低人口密度、死亡计数较少等条件，通过气象同质分组与地区阈值实现本地化。印度热浪框架则把空间监测和时间预测分为两个模块。本题拟参考这些处理方式，组织有限数据条件下的模型迁移、校准和运行验证。', ['E-068ce12dc1d5', 'E-b0ff1a91d613'])],
    },
    'topic-phage-v2': {
        'C1': [
            ('噬菌体1513研究同时记录了体外剂量依赖抑菌与小鼠肺炎模型中的肺部载菌量、炎症和生存结局。本题拟借鉴这种体外与体内联结的评价方式，为单药与鸡尾酒方案设置相同的结局指标和对照条件。', ['E-c18c12485764']),
            ('铜绿假单胞菌噬菌体TG2研究测量了感染复数、体外抑菌活性和一步生长曲线；肺炎克雷伯菌噬菌体643研究记录了潜伏期、裂解周期及基因组信息。本题拟以这些表征维度描述候选组分，再比较其单独和组合应用的效果。', ['E-504669e15af7', 'E-0947201c36a8']),
            ('耐药菌噬菌体防控综述汇集了感染动物存活率改善的研究。本题拟将动物存活率与器官载菌量同时作为体内结局，比较体外抑菌效果相近的单药与组合方案在动物模型中的表现。', ['E-cfdffadcafb5'])],
        'C2': [
            ('肺炎克雷伯菌个体化噬菌体治疗研究通过全基因组分析、基因敲除和吸附试验联系受体变化与噬菌体抗性，并在小鼠和斑马鱼中评价毒力。本题拟参考这一机制研究路径，将宿主受体变异、体外感染特征与动物模型表现联结。', ['E-3868ec4e512a']),
            ('OmpC缺失型噬菌体抗性肺炎克雷伯菌研究比较了生长、毒力、药物敏感性和转录变化。本题拟参考其亲本与变异株的比较方式，分析受体改变对感染特性及后续疗效评价的影响。', ['E-0f4946a7c69e'])],
        'C3': [
            ('个体化治疗病例中的噬菌体抗性菌株出现fabF缺失与脂多糖结构改变，并在动物模型中表现出毒力代价。OmpC缺失研究则记录了较有限的生长和毒力代价，以及部分抗生素耐受增加。本题拟比较不同抗性机制对应的代价差异。', ['E-3868ec4e512a', 'E-0f4946a7c69e']),
            ('铜绿假单胞菌噬菌体预适应研究比较进化前后噬菌体抑制菌密度和抗性形成的情况，并测量抗性伴随的生长代价。本题拟参考其进化前后与不同菌株的对照方式，组织抗性代价的体外筛查及动物验证。', ['E-2b389f1e44fd'])],
        'C4': [
            ('多西环素与利福平联用研究以棋盘法、时间杀菌曲线和小鼠肺部感染模型联结体外联合评价与体内结局。本题拟借鉴这种分层评价设计，为噬菌体与抗生素组合安排体外筛查和动物模型对照。', ['E-a0fe5dc6891b']),
            ('沙门菌研究在噬菌体和抗生素单独或联合暴露后比较药敏、适应度与抗性形成，并记录两类抗性之间的权衡。本题拟参考其处理分组与连续暴露观察方式，分析碳青霉烯耐药菌联用效果的持续性。', ['E-8776856dc922'])],
        'C5': [
            ('OmpC缺失研究把外膜蛋白表达、噬菌体抗性和抗生素敏感性联系起来；沙门菌联合暴露研究也记录了噬菌体抗性与药敏变化的权衡。本题拟参考这些评价维度，筛查受体变异后仍适合联用的噬菌体与药物组合。', ['E-0f4946a7c69e', 'E-8776856dc922']),
            ('噬菌体643与TG2研究分别记录了热稳定性、酸碱耐受性、感染特征和基因组信息。本题拟将这些表征项目纳入候选组分的质量记录，并结合受体变异后的药敏结果组织联合方案筛选。', ['E-0947201c36a8', 'E-504669e15af7'])],
    },
    'topic-perovskite-v2': {
        'C1': [
            ('PC60BM界面钝化研究结合老化与光谱、电学表征，观察到钙钛矿的初始降解从界面开始。氧化物电子传输层研究进一步通过多种表征联系界面优先热分解与氧迁移。本题拟据此设置界面和体相的失效定位对照，分析面积放大后的变化。', ['E-7a7e5c053276', 'E-1b4cd95ba6cc']),
            ('PIB封装研究比较边缘密封与覆盖封装，并通过湿热和热循环跟踪效率变化。本题拟参考其封装结构比较与老化记录方式，将封装边界作为失效位置观测的一个维度。', ['E-8d4e65573b38'])],
        'C2': [
            ('NiOx钝化研究联结XPS、XRD和SEM表征与器件运行测试，发现结构稳定性和运行稳定性的变化存在差异。本题拟参考这种结构与性能同步评价方式，在不同应力组合下比较钝化处理的效果。', ['E-4e1d703d9711']),
            ('硫酸铵处理TiO2的研究记录了最大功率点附近短时运行的效率保持，以及热老化样品中的水合物差异。湿度寿命模型研究则从气候、结构与材料组成分析水分吸收和传输。本题拟分别设置界面处理与湿度载荷的比较环节。', ['E-34cb4d0828a8', 'E-0735f4166652'])],
        'C3': [
            ('碳基无空穴传输层钙钛矿研究同时开展恒温、热冲击、湿热和偏压加速老化，并用RPM拟合性能衰减。本题拟参考其多应力实验与预测值比较方式，建立加速结果与户外观测的对照数据。', ['E-366a54da2fb8']),
            ('III-V多结电池研究使用Arrhenius-Weibull模型拟合不同温度下的失效分布，并发现寿命评估对标称温度敏感。光伏湿度模型研究依据实际气候进行时间转换。本题拟参考这些温度核查和应力转换方法，检验钙钛矿寿命映射的误差来源。', ['E-1fb766dee8e4', 'E-0735f4166652'])],
        'C5': [
            ('反向偏压研究结合光学、微结构和电学表征，观察到高导电分流优先出现在金属电极覆盖区域，并随偏压和持续时间变化。本题拟借鉴这种多手段定位方式，比较不同面积器件在反向偏压下的失效分布。', ['E-173abfb18982']),
            ('银直接接触钙钛矿的模型研究通过XPS等手段跟踪银向AgI、AgBr转变及界面退化，提出气相降解产物参与迁移。本题拟参考其组分和形貌表征，将银电极区域的化学变化与失效位置联结。', ['E-3b1e6f63b614'])],
        'C4': [
            ('硫酸铵处理TiO2研究记录了界面处理后的运行与热稳定性，PIB研究则以封装结构比较、湿热和热循环评价阻湿效果。本题拟分别设置界面处理、封装及组合对照，比较两种措施在不同老化条件中的作用。', ['E-34cb4d0828a8', 'E-8d4e65573b38']),
            ('碳基钙钛矿加速老化研究将湿度叠加高温、温度突变与偏压等应力分别评价，并用RPM描述衰减。湿度模型研究根据运行地点气候估算水分载荷。本题拟参考其应力拆分和气候载荷分析，比较组合处理在加速与户外条件下的差异。', ['E-366a54da2fb8', 'E-0735f4166652'])],
    },
}


def main():
    REVISION_ROOT.mkdir(parents=True, exist_ok=True)
    for name, reviews in REVIEWS.items():
        with gzip.open(CASE_ROOT / 'snapshots' / CASE_SNAPSHOT_VERSION / f'{name}.json.gz', 'rt', encoding='utf-8') as stream:
            state = canonical_state(json.load(stream)['detail']['state'])
        sources = {e.evidence_id: e for e in state.evidence_pool}
        rows = [{'candidate_id': c.candidate_id, 'statements': [
            {'text': text, 'evidence_ids': ids, 'basis_quotes': [
                {'evidence_id': eid, 'quote': source_content(sources[eid])} for eid in ids]}
            for text, ids in reviews[c.candidate_id]]} for c in state.candidates]
        used = {eid for r in rows for s in r['statements'] for eid in s['evidence_ids']}
        packet = synthesis_packet(state)
        result = {'version': VERSION, 'key': revision_key(state), 'task_or_case': name,
                  'source_review_passed': True, 'review_method': 'source_read_editorial_revision',
                  'candidates': rows, 'gaps': [], 'report_revisions': [],
                  'excluded_sources': [{'evidence_id': s['evidence_id'], 'reason':
                      '当前五题采用了更直接的对象、方法或数据来源，该条未纳入正式候选题依据。'}
                      for s in packet['sources'] if s['evidence_id'] not in used]}
        # Rebuild overview passages which cite sources absent from the actual
        # candidate design. Use concrete sourced content, not an uncited stub.
        for passage in packet['report_passages']:
            if not set(passage['evidence_ids']) <= used:
                selected = rows[2 if '后续' in passage['text'] else 0]['statements']
                text = ' '.join(s['text'] for s in selected)
                ids = list(dict.fromkeys(eid for s in selected for eid in s['evidence_ids']))
                result['report_revisions'].append({'path': passage['path'], 'text': text, 'evidence_ids': ids,
                    'basis_quotes': [{'evidence_id': eid, 'quote': source_content(sources[eid])} for eid in ids]})
        errors = synthesis_errors(result, packet)
        if errors:
            raise ValueError((name, errors))
        (REVISION_ROOT / f'{result["key"]}.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        print(name, 'reviewed', len(used), 'sources')


if __name__ == '__main__':
    main()
