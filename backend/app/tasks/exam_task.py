from pathlib import Path

from loguru import logger

from backend.app.database import get_sync_db
from backend.app.models.exam import Exam
from backend.app.services.exam_service import (
    save_exam_events_sync,
    save_exam_scores_sync,
)
from backend.app.services.remote_report_service import post_exam_evaluation_sync
from backend.app.services.transcript_service import (
    dump_audio_timeline_json,
    save_audio_timeline_sync,
)
from backend.app.services.voiceprint_service import (
    load_library_snapshot,
    load_manual_role_map,
)
from backend.app.tasks.celery_app import celery_app


def build_pipeline_voiceprint_args(
    db,
    exam_id: int,
    _load_snapshot=load_library_snapshot,
    _load_manual=load_manual_role_map,
) -> dict:
    """读声纹库快照 + 该考试 manual 映射, 组装成 process() 的声纹参数.

    任一读取失败降级为空 (不阻断主流程).
    """
    try:
        snapshot = _load_snapshot(db)
    except Exception as exc:
        logger.warning(f"[考试 {exam_id}] 读声纹库快照失败 (降级空): {exc}")
        snapshot = []
    try:
        manual = _load_manual(db, exam_id)
    except Exception as exc:
        logger.warning(f"[考试 {exam_id}] 读 manual 映射失败 (降级空): {exc}")
        manual = {}
    return {"voiceprint_library": snapshot, "manual_speaker_role_map": manual}


@celery_app.task(bind=True, max_retries=2, default_retry_delay=30)
def process_exam_task(self, exam_id: int, video_path: str):
    """Celery 异步任务: 执行 AI 分析管线并将结果存入数据库。

    主要步骤:
        1. 标记考试状态为 processing
        2. 调用 ExaminationPipeline 完成视频/音频/融合/评分/标注视频生成
        3. 把事件、评分明细、标注视频路径写回数据库
        4. 任意阶段异常都会回滚事务、记录中文堆栈, 并交给 Celery 重试
    """
    # [流转] ⑤ worker 接单: 任务已从 broker 出队进入解析. 与上传侧 "[流转] ④ 已派发"
    # 对应, 若④有而⑤迟迟不出现, 说明 worker 未消费 (worker 挂 / broker 队列积压).
    logger.info(f"[流转] ⑤ worker 接单, 开始处理视频: exam_id={exam_id}, video_path={video_path}")

    # 入参校验: video_path 必须真实存在, 否则直接判失败 (防止 retry 浪费 GPU 时间)
    if not Path(video_path).exists():
        logger.error(
            f"[考试 {exam_id}] 视频文件不存在, 终止任务: video_path={video_path}"
        )
        db_gen = get_sync_db()
        db = next(db_gen)
        try:
            exam = db.query(Exam).filter(Exam.id == exam_id).first()
            if exam:
                exam.status = "failed"
                exam.error_message = f"视频文件不存在: {video_path}"
                db.commit()
        finally:
            try:
                next(db_gen, None)
            except StopIteration:
                pass
        return {"status": "failed", "error": "video file not found"}

    db_gen = get_sync_db()
    db = next(db_gen)

    try:
        exam = db.query(Exam).filter(Exam.id == exam_id).first()
        if not exam:
            logger.error(f"[考试 {exam_id}] 数据库未找到考试记录, 任务终止")
            return {"status": "failed", "error": "Exam not found"}

        exam.status = "processing"
        db.flush()

        self.update_state(state="PROGRESS", meta={"progress": 10})

        from ai_engine.config import get_ai_config
        from ai_engine.pipeline import ExaminationPipeline

        def _progress(progress, stage, substep, detail=""):
            # Celery 进度回调: 把流水线 0~100 的进度透传给前端轮询接口
            self.update_state(
                state="PROGRESS",
                meta={
                    "progress": progress,
                    "stage": stage,
                    "substep": substep,
                    "detail": detail,
                },
            )

        # 查询关联的 CPR 指标 (设备上报, 可选)
        from backend.app.models.cpr_metrics import CprMetrics

        metrics_row = (
            db.query(CprMetrics).filter(CprMetrics.exam_id == exam_id).first()
        )
        sensor_dict = None
        if metrics_row:
            sensor_dict = {
                # 派生指标 - 现有评分规则消费
                "compression_compliance_rate": metrics_row.compression_compliance_rate,
                "ventilation_compliance_rate": metrics_row.ventilation_compliance_rate,
                "ccf_percentage": metrics_row.ccf_percentage,
                # 原始计数透传 - 后续若新增更细粒度评分规则可直接使用
                "press_total": metrics_row.press_total,
                "press_correct": metrics_row.press_correct,
                "blow_total": metrics_row.blow_total,
                "blow_correct": metrics_row.blow_correct,
            }
            logger.info(f"[考试 {exam_id}] 已加载 CPR 指标: {sensor_dict}")

        # 执行 AI 分析管线 (视频分析 + 音频分析 + 融合评分 + 标注视频生成)
        logger.info(f"[考试 {exam_id}] 启动 AI 流水线")
        pipeline = ExaminationPipeline(
            config=get_ai_config(), progress_callback=_progress
        )
        vp_args = build_pipeline_voiceprint_args(db, exam_id)
        result = pipeline.process(
            video_path,
            sensor_data=sensor_dict,
            voiceprint_library=vp_args["voiceprint_library"],
            manual_speaker_role_map=vp_args["manual_speaker_role_map"],
        )
        logger.info(
            f"[考试 {exam_id}] AI 流水线返回: events={len(result.get('events', []))}, "
            f"timeline={len(result.get('timeline', []))}, "
            f"processed_video_path={result.get('processed_video_path', '')!r}"
        )

        self.update_state(state="PROGRESS", meta={"progress": 80})

        # 保存事件到数据库
        events = result.get("events", [])
        save_exam_events_sync(db, exam_id, events)
        logger.info(f"[考试 {exam_id}] 已写入事件 {len(events)} 条")

        self.update_state(state="PROGRESS", meta={"progress": 87})

        # 保存音频时间轴 (transcripts + speaker_role_maps + outputs JSON)
        audio_result = result.get("audio_result") or {}
        if audio_result:
            try:
                save_audio_timeline_sync(db, exam_id, audio_result)
                # 同步落 JSON, 路径用 settings.output_dir 保证 api 容器也能读
                from backend.app.config import settings as _settings

                dump_audio_timeline_json(
                    output_dir=_settings.output_dir,
                    exam_id=exam_id,
                    audio_result=audio_result,
                )
            except Exception as exc:
                logger.exception(
                    f"[考试 {exam_id}] 音频时间轴持久化失败: {exc} (流程继续)"
                )

        self.update_state(state="PROGRESS", meta={"progress": 90})

        # 保存评分结果到数据库
        score_result = result.get("scores", {})
        save_exam_scores_sync(db, exam_id, score_result)
        logger.info(
            f"[流转] ⑥ 评分明细已入库: exam_id={exam_id}, "
            f"items={len(score_result.get('items', []))}, "
            f"total_score={score_result.get('total_score', 0.0)}"
        )

        # 生成 PDF 评分报告并落盘 (副产物失败不阻塞主流程, 仅记录堆栈)
        # 复用 backend.app.services.report_service.generate_pdf_report 同一份渲染逻辑,
        # 写入路径与标注视频同目录, 入库为绝对路径方便跨容器寻址
        try:
            from backend.app.config import settings as _settings
            from backend.app.services.report_service import generate_pdf_report

            pdf_bytes = generate_pdf_report(
                exam_id=exam_id,
                score_result=score_result,
                created_at=str(exam.created_at),
            )
            pdf_output_dir = Path(_settings.output_dir).resolve()
            pdf_output_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = pdf_output_dir / f"exam_{exam_id}_report.pdf"
            pdf_path.write_bytes(pdf_bytes)
            exam.report_pdf_url = str(pdf_path)
            logger.info(
                f"[考试 {exam_id}] PDF 报告已生成并入库: path={pdf_path}, "
                f"size={len(pdf_bytes) / 1024:.1f}KB"
            )
        except Exception as exc:
            logger.exception(
                f"[考试 {exam_id}] PDF 报告生成失败 (主流程继续, 字段保持 NULL): {exc}"
            )

        # 保存标注视频路径到数据库 (统一入库为绝对路径, 跨容器/跨工作目录可寻址)
        processed_video_path = result.get("processed_video_path", "")
        if processed_video_path:
            abs_processed = str(Path(processed_video_path).resolve())
            exam.processed_video_url = abs_processed
            logger.info(
                f"[考试 {exam_id}] 标注视频路径已写入数据库: {abs_processed}"
            )
        else:
            logger.warning(
                f"[考试 {exam_id}] 流水线未返回标注视频路径 (可能因姿态检测无结果或视频写出失败), "
                f"processed_video_url 字段保持为 NULL"
            )

        exam.total_score = score_result.get("total_score", 0.0)
        exam.status = "completed"

        # commit 前先抓取所有上报所需字段 - sync session 默认 expire_on_commit=True,
        # 提交后再访问 ORM 对象会触发隐式 refresh, 这里显式取值更可控
        report_device_code = exam.device_code
        report_total_score = exam.total_score
        report_created_at = exam.created_at
        report_session_duration = (
            metrics_row.session_duration_sec if metrics_row else None
        )

        db.commit()

        # 远端考核中心数据上报 - 必须在 commit 之后, 这样远端拉取本服务回链 URL 时
        # 数据库已落盘 status=completed; 失败仅记日志, 不影响本地任务结果.
        # 这里加一行明确的入口日志, 便于在 worker 容器日志里 grep 到调用点是否真的执行到了.
        logger.info(
            f"[流转] ⑦ 进入远端考核中心上报阶段: exam_id={exam_id}, "
            f"device_code={report_device_code}, total_score={report_total_score}"
        )
        post_exam_evaluation_sync(
            exam_id=exam_id,
            device_code=report_device_code,
            total_score=report_total_score,
            created_at=report_created_at,
            session_duration_sec=report_session_duration,
        )

        logger.info(
            f"[流转] ⑧ 本地流程结束: exam_id={exam_id}, total_score={exam.total_score}, "
            f"processed_video_url={exam.processed_video_url}"
        )
        return {
            "status": "completed",
            "exam_id": exam_id,
            "total_score": exam.total_score,
            "processed_video_path": processed_video_path,
        }

    except Exception as exc:
        # 主流程异常: 回滚事务, 用 logger.exception 输出完整堆栈
        db.rollback()
        logger.exception(f"[流转] ✗ 解析处理失败 (将回滚并交给 Celery 重试): exam_id={exam_id}, err={exc}")

        try:
            exam = db.query(Exam).filter(Exam.id == exam_id).first()
            if exam:
                exam.status = "failed"
                exam.error_message = str(exc)[:500]
                db.commit()
        except Exception:
            db.rollback()

        raise self.retry(exc=exc)

    finally:
        try:
            next(db_gen, None)
        except StopIteration:
            pass
