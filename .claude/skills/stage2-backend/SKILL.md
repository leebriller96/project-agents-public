---
name: stage2-backend
description: 2단계 Backend 개발 — 최초 1회 프로젝트 골격(scaffold) 후 slice별로 Migration→Mapper→Service→API→OpenAPI 계약→단위테스트 순으로 개발하는 방법론. /stage2 수행 시 사용. 스택별 규칙은 profiles/ 참조.
---

# 2단계 Backend 방법론

목표: slice 하나를 **근거 문서대로, 계약(OpenAPI)과 단위테스트를 갖춘 상태로** 완성한다.
스택별 구체 규칙은 `profiles/<stack.backend.profile>.md` 를 읽고 따른다. 프로필 파일이 없으면 이 문서의 범용 규칙만 적용하고 레포트에 "프로필 없음" 을 남긴다.

## A. 골격 (scaffold) — 최초 1회

`state.yaml → stages.stage2_scaffold` 가 `done` 이 아니면 slice 작업 전에 수행한다. 골격은 **slice 코드가 하나도 없는 상태**에서 만든다.

0. **환경 점검 (골격 전 필수)**: 설치된 JDK 버전(`java -version`), 빌드 도구(`gradle`/`mvn` CLI 또는 `~/.gradle/wrapper/dists` 의 캐시된 배포본), Docker 데몬(`docker info`), DB CLI, Node, 그리고 6단계용 SAST(semgrep/gitleaks/osv-scanner — 없으면 사용자에게 미리 알림)를 확인해
   `config/project.yaml → stack` 과 대조한다. 불일치(예: config 17 vs 설치 21)는 **config 를 설치본에 맞추거나 사용자에게 알린 뒤** 진행하고 레포트 "환경" 절에 기록한다.
   빌드 도구가 없으면 wrapper 캐시의 배포본으로 `gradle wrapper` 를 만들고, 그것도 없으면 `blocked` (게이트를 통과할 수 없으므로).
   Docker 가 없으면 Mapper 테스트는 H2 `MODE=MySQL` 로 폴백하고 명시한다.
1. 빌드 설정 (`<target_dir>/backend/`): 언어·프레임워크 버전은 `config/project.yaml → stack` 대로. 의존성은 프로필의 기본 목록
   **+ brief §7·§8 을 훑어 slice 가 필요로 할 기능성 의존성(엑셀 POI, PDF, 메일, 파일 저장, 캐시 등)을 미리 추가**한다. slice 는 `build.gradle` 을 수정할 수 없으므로 여기서 빠지면 3단계까지 대안 구현으로 버텨야 한다.
2. 패키지 구조: `<base_package>/` 아래 `common/`(응답·예외·로깅·보안·설정) 과 slice 별 패키지 자리.
3. 공통 뼈대 — 프로필이 정하는 것들: 공통 응답 포맷, 에러 코드 체계·전역 예외 처리, 요청/응답 로깅, 인증/인가 골격, 페이징 규약, 감사 컬럼 처리, MyBatis(또는 ORM) 설정, 프로파일별 설정(local/dev/prod).
   **운영 로깅 기반은 골격이 반드시 만든다**: 요청마다 `traceId` 를 MDC 에 넣고 응답 헤더(`X-Trace-Id`)로 돌려주는 필터, `logback-spring.xml`(패턴에 `%X{traceId}`, 프로파일별 레벨 — local/dev DEBUG·prod INFO, prod 는 파일 롤링), 민감정보 마스킹 유틸. 골격 자신도 §B-7 규칙을 지킨다(slice 가 골격을 본보기로 삼는다).
4. DB: `db/migration/V0001__baseline.sql` 에 공통 테이블(공통코드·감사 등 brief 에 근거가 있는 것만).
5. 테스트 기반: 단위테스트 프레임워크 설정, 테스트용 DB(H2 MySQL 모드 또는 testcontainers) 설정, 샘플 테스트 1개.
6. `<target_dir>/backend/CONVENTIONS.md`: 패키지 규칙, 네이밍, 응답/에러 규약, 트랜잭션 경계, 테스트 규약, **문서화 주석·로깅 규약(§B-7 을 프로젝트 용어로 옮긴 것)**. 이후 모든 slice 와 reviewer 가 이 문서를 기준으로 삼는다.
7. 게이트: 빌드 + 샘플 테스트 통과. 통과하면 `stage2_scaffold: done`, 사용자에게 구조 요약을 보여준다.
8. (통합 테스트 대비) 골격은 **테스트 계정 seed**(사용자·관리자 각 1, BCrypt 해시, `test`/`local` 프로파일 한정) 와 그 계정 정보를 `docs/test/README.md`(또는 골격 README) 에 남긴다 — 5단계가 계정을 만들어 넣느라 fixture 로 운영 seed 를 덮는 일이 없게.
9. 골격 테스트는 slice 가 채워도 깨지지 않게 쓴다 — "핸들러 없어 404" 같은 빈 상태 전제 대신 "401 아님 + 응답 봉투" 수준. 모듈에 `@SpringBootTest` 가 둘 이상이면 DB 상태를 공유하므로 골격이 `src/test/resources/cleanup.sql` + `@Sql(executionPhase=AFTER_TEST_METHOD)` 패턴을 제공한다. **`@SpringBootTest(properties="spring.datasource.url=jdbc:h2:mem:…")` 로 DB 를 분리하지 말 것** — 테스트 속성이 `-Pmysql` 프로파일보다 우선해 MySQL 게이트에서 컨텍스트가 깨진다.

brief §3 컨벤션과 프로필 기본값이 다르면 brief 를 우선한다.

## B. slice 개발 — 계층 순서

입력: `PROJECT_BRIEF.md`, `slices.yaml` 의 해당 slice 항목, brief 가 가리키는 원문 절, (migration) 해당 slice 의 AS-IS 프로그램·테이블, `CONVENTIONS.md`, `depends_on` slice 의 OpenAPI 계약.

### B-0. 공통 계약 소비 (mode: migration · pipeline-core §17)
- 공통(유틸·상위 클래스·공통 DAO·공유 Mapper)은 `/stage2 common-port` 에서 `common-porter` 가 이미 TO-BE 로 옮겼다. 업무 slice 는 **호출만** 한다.
- 오케스트레이터가 준 "이 slice 가 쓰는 공통 계약 항목 표" 의 `tobe` 를 쓴다. AS-IS 에서 상속으로 쓰던 것(`m()`·`super.m()`)은 CONVENTIONS 의 대응표대로 바꾼다.
- **금지**: 공통 메서드를 업무 패키지에 복사·재구현(이름을 바꾼 private 메서드 포함), 공통 모듈 파일 수정, 공유 Mapper statement 를 업무 Mapper 에 복제.
  gate `common-integrity` 가 본문 유사도로 잡아 FAIL 로 만든다.
- 계약에 없는 공통이 필요하면 `python tools/common_contract.py request --slice <id> --asis "<클래스#메서드/인자수>" --reason "…"`(또는 `--need "…"`)로
  공통 요청(CR)을 남기고, 그 기능만 `blocked` 로 보고한다(나머지는 진행). 임시 구현하지 않는다.
- owner=`slice:<id>` 로 결정된 항목(사람 결정)만 이 slice 가 가져와 구현한다.

### B-1. Migration (DDL)
- slice 의 엔티티를 테이블로 설계한다. 근거: 테이블정의서/ERD > 요구사항 > AS-IS DDL.
- **(migration) AS-IS 를 옮기는 slice 는 새 테이블을 만들지 않는다.** 추가 요건·프로세스 변경이 없는 한 AS-IS 테이블을 그대로 쓴다 —
  기존 DDL 은 target 의 마이그레이션 디렉터리(AS-IS ddl 대역)에 이미 있다. 같은 용도의 테이블을 다른 이름으로 CREATE 하면 이관·운영 데이터가 갈라진다.
  컬럼이 모자라면 근거와 함께 `ALTER` 로 더한다. 새 테이블은 신규 요구사항 기능에만, 테이블 이름과 요구사항 근거를 judgments 에 적는다.
  gate `asis-table-reuse` 가 AS-IS 테이블 재생성과 근거 없는 새 테이블을 FAIL 로 막는다.
- 파일: `db/migration/V<yyMMddHHmm>__<slice>_<설명>.sql`. 골격 baseline 은 수정하지 않는다.
- migration 모드: `docs/deliverables/mapping/<slice>-table-mapping.md` 에 AS-IS 테이블·컬럼 → TO-BE 매핑표를 쓴다 (유지/변경/폐기/신규 표시, 변환 규칙). 표준 감사 컬럼 도입 시 AS-IS 감사 컬럼 → 표준 컬럼 이름·값 변환 규칙, 업무 구분 숫자 코드 → 코드마스터 대응을 포함. 데이터 이관 SQL 은 Flyway 데이터 이관 대역(또는 별도 스크립트)으로 분리.
- 다른 slice 소유 테이블은 참조(FK)만 하고 만들지 않는다.
- 사람이 "이 테이블 데이터 채우기는 SQL(Flyway)이 아니라 이관 작업북·스크립트에 둔다" 고 정하면, 그 테이블 이름으로 마이그레이션 디렉터리 전체(모든 대역)를 검색해
  INSERT·UPDATE·DELETE·REPLACE 문장을 전수 목록으로 만들고 같은 RR 에서 모두 뺀다. 그 파일을 읽는 시험도 함께 고치고, 기대 동작 시험에 'Flyway 전체 적용 뒤 그 테이블 행 0' 단언을 둔다(LESSONS).
- 모든 테이블·컬럼에 한글 `COMMENT` 를 단다(8단계 테이블 정의서의 원천). 코드값 컬럼은 값 목록을 적는다(`'상태 (01:접수, 02:승인)'`). 이모지 금지(pipeline-core §15).

### B-2. Mapper / Repository
- 테이블당 Mapper 1개를 기본으로. 쿼리는 slice 가 필요로 하는 것만 만든다.
- 동적 SQL 은 프로필 규칙대로. 문자열 결합 SQL 금지(6단계에서 잡힌다).
- AS-IS 에 SQL 이 있으면 의미를 유지하되 TO-BE 스키마에 맞춰 다시 쓴다. 저장 프로시저는 서비스 로직으로 옮기고 매핑표에 기록.
- **migration + Oracle 방언**: `sql-migrator` 를 `convert <slice>` 로 먼저 호출해 Mapper 인터페이스·XML·DTO·매핑표(`<slice>-sql-mapping.md`)·Mapper 테스트를 받은 뒤, backend-developer 는 그 시그니처로 서비스를 만든다(`migration-sql` 스킬). `sqlSession` 직접 호출 잔존 0.

### B-2-1. 기능 추적표 (migration 게이트)
- `docs/deliverables/mapping/<slice>-function-mapping.md`: `ASIS_FUNCTION_CONTRACTS.md` 의 이 slice 행마다 → TO-BE 구현(컨트롤러 메서드·서비스·Mapper)·동작 차이(없음 | §12 결정 근거 | RR)·특성화 테스트 ID. **모든 행이 채워져야 slice done** — "미이관" 은 §12 폐기 결정 근거 없이는 허용하지 않는다(조용한 기능 누락 차단).
- 동작이 AS-IS 와 달라지는 곳은 요구사항/§12 근거·사람이 승인한 TO-BE 규약·방언 등가 보정일 때만 허용. **AS-IS 결함·권한 공백도 에이전트 판단으로 정상화하지 않는다**(pipeline-core 12절) - AS-IS 동작을 유지하고 결함은 OI 로, 개선 제안은 RR(low).
- "근거 부족" 으로 올리기 전에 brief **§12-A R행(상태 "확인 요청" 포함)과 §12-B/C 전부**를 grep 으로 대조한다. 이미 결정된 항목을 근거 부족으로 올리면 3단계에 불필요한 결정 요청이 생긴다.
- AS-IS 와 다른 **비기능 세부**(다운로드 `Content-Length` 산출원, 정렬 오류 처리, 오류 코드)도 동작 차이 열에 적는다 — "기능이 같다" 로 넘기지 않는다.

### B-3. Service
- 트랜잭션 경계는 서비스 메서드. 비즈니스 규칙은 요구사항 ID 를 주석으로 단다 (`// REQ-011: 재고 부족 시 주문 불가`).
- 다른 slice 기능은 그 slice 의 서비스 인터페이스(또는 API)로만 호출한다. 남의 Mapper 를 직접 쓰지 않는다.
- 외부 호출(메일·메신저·HTTP 연동)은 DB 연결을 쥔 채 기다리지 않게 둔다. `@Transactional` 안은 물론 `TransactionSynchronization.afterCommit` 안도 연결이 아직 반납되지 않은 상태다(실측: 외부 지연 때 커넥션 풀이 바닥나 무관한 목록 조회가 수 초 지연). 커밋 뒤 비동기 실행·이벤트 리스너(`@TransactionalEventListener` + 별도 실행기) 등으로 연결 반납 뒤에 부르고, 외부 지연을 흉내 낸 동시성 시험으로 확인한다. AS-IS 가 같은 구조면 동작은 그대로 두되 RR 로 남긴다.
- 근거가 없는 규칙은 구현하지 말고 레포트 "근거 부족" 에 적는다.

### B-4. API (Controller)
- 경로: `<api_prefix>/<slice>/...`. 응답·에러는 공통 포맷.
- 입력 검증은 DTO 레벨에서. 인증/인가는 골격의 방식대로 어노테이션/필터로.

### B-5. OpenAPI 계약
- slice 오류 코드마다 **사용자 문구**를 계약 description(오류 응답 표)에 싣는다 — 어노테이션은 컴파일 상수만 받으므로 `<Slice>ErrorCode.Msg` 상수 클래스를 두고 enum·서비스·`@ApiResponse` 가 같은 상수를 참조(어긋날 수 없게), 공통 코드 문구는 리플렉션 테스트로 `CommonErrorCode.message()` 와 대조. 오류 코드마다 **`fieldErrors` 있음(필드명)/없음** 을 description 에 명시한다(FE 가 표시 위치를 결정하는 근거). Bean Validation `message=` 의 fieldErrors 문구도 같은 `Msg.FIELD_*` 상수(리터럴 0)이고 Contract 테스트가 DTO 문구까지 대조. 오류 응답은 전부 `@Content(schema=@Schema(implementation=ApiResponse.class))` 로 공용 오류 봉투를 가리킨다(성공 봉투 타입 참조 금지 — slice 간 규약 불일치 사례) — FE 가 같은 규칙을 먼저 막을 때 서버와 같은 문구를 쓸 수 있어야 한다(계약만 보고 개발하는 원칙의 필수 조건).
- `<target_dir>/docs/api/<slice>.yaml` (OpenAPI 3.x). 코드에서 생성하든 손으로 쓰든, **실제 컨트롤러와 일치**해야 한다.
- 스키마·예시·에러 응답·인증 요구를 포함한다. 4단계는 이 파일만 보고 개발하므로 설명은 한글로 충분히.
- `depends_on` slice 계약과 타입이 겹치면 그 정의를 `$ref` 로 참조한다.

### B-6. 단위테스트
- Service: 비즈니스 규칙마다 최소 1개 (정상 + 경계/예외). Mapper: 주요 쿼리 실제 DB(테스트 DB)로. Controller: 요청 검증·응답 포맷.
- 테스트 이름은 한글 설명 허용(`@DisplayName`). 요구사항 ID 를 테스트에 연결한다.
- 외부 연동은 테스트 더블. 실서버·실데이터 금지. "파일 없음" 더블은 플랫폼 경로 리터럴(`Z:/no/such`) 이 아니라 `Resource` 목(`exists()=false`).
- 여러 모듈이 함께 쓰는 시험 지원 코드(test-jar 등)에 최상위 `@SpringBootConfiguration`·`@SpringBootApplication` 시험 앱을 두지 않는다. 다른 모듈의 컴포넌트 스캔에 걸려 문맥이 깨진다(실측: 문맥 오류가 여러 건 났다). 필요하면 정적 내부 클래스로 두거나 어느 모듈의 스캔 범위에도 들지 않는 패키지에 둔다.
- **주석 문구를 단언하지 않는다.** 판단·계약 번호, AS-IS 파일:줄, 파이프라인 표지가 주석에 있는지 보는 단언은 납품 정리(9단계)에서 깨진다.
  실측: 정리 뒤 7건이 실패했다. 주석으로 옮긴 원문 SQL 의 보존을 확인할 때는 원문 본문을 단언하고, 경계 표지는 정리 규칙이 바꾸지 않는 문자열만 쓴다.
- 파일 다운로드 특성화 테스트는 **실물 바이트 수 == `Content-Length`** 를 단언한다(DB 크기 컬럼은 표시용, 헤더는 `Resource.contentLength()`).

### B-8. 계약 선행과 잠긴 기대 동작 테스트 (pipeline-core §18)
- `contract <slice>` 작업: B-1(DDL)·B-5(OpenAPI 계약)와 컨트롤러·서비스·DTO·Mapper 인터페이스의 **시그니처**, 본문은
  `throw new UnsupportedOperationException("미구현: <slice>")` 스텁까지만. 빌드는 통과해야 한다(spec 이 컴파일되도록).
- `implement <slice>` 작업: 잠긴 spec(`…/spec/<slice 패키지명>/`)을 **읽기만** 하고 구현으로 통과시킨다. spec 수정·삭제·`@Disabled` 는 훅이 막고 gate 가 해시로 잡는다.
  spec 이 틀렸다고 판단되면 근거(AS-IS 파일:라인, 동작 계약 행)를 보고의 `deviations` 에 적고 그 테스트만 실패로 둔 채 `blocked` 로 보고한다(사람 판단).
- 레포트 `gates[]` 에 spec 스위트를 따로 적는다: `{"kind": "test", "suite": "spec", "command": "…", "test_count": …, "results": ["…/TEST-*spec*.xml"]}`.

### B-7. 상품화 품질 — 문서화 주석·로깅 (모든 slice·골격·refactor 공통)

빌드·테스트가 통과해도 납품 코드로는 부족하다. 아래는 `tools/quality.py` 가 같은 기준으로 기계 점검하는 규칙이다(규칙 ID 는 도구 출력과 같다).

| 규칙 ID | 무엇을 | 어떻게 |
|---|---|---|
| JAVA-DOC-TYPE | 모든 최상위 타입(class·interface·enum·record) | `/** 역할 한 줄. (slice: <id>) */` — 요구사항에서 나온 타입은 REQ ID 도 |
| JAVA-DOC-METHOD | Controller·Service·Mapper 의 공개 메서드 | `/** 동작 요약 + @param·@return·(있으면)@throws + 업무 규칙 REQ ID */`. `@Override` 구현은 인터페이스 문서를 따르므로 생략 가능 |
| JAVA-LOGGER | Service·예외 처리기·배치/스케줄러 | `@Slf4j`(lombok) 또는 `LoggerFactory.getLogger`. 상태 변경(등록·수정·삭제·승인)은 `info` 로 **식별자만**(`log.info("공지 등록 id={}", id)`), 업무 예외는 `warn`, 시스템 예외는 `error` + 예외 객체 |
| JAVA-LOG-CONCAT | 로그 메시지 | `{}` 자리표시자. `+` 결합 금지 |
| JAVA-LOG-SENSITIVE | 로그 인자 | 비밀번호·토큰·주민번호·카드번호·계좌번호 변수를 인자로 넘기지 않는다. 개인정보(이름·연락처·이메일)는 마스킹 유틸을 거친다 |
| JAVA-CONSOLE | 출력 | `System.out/err`·`printStackTrace()` 금지 |
| JAVA-EMPTY-CATCH | 예외 처리 | 빈 catch 금지. 의도된 무시는 사유 주석(`// 조회수 실패는 조회를 막지 않는다 (REQ-011)`) |
| JAVA-NO-MDC·NO-LOGBACK | 골격 | §A-3 의 traceId 필터·`logback-spring.xml` |
| NO-EMOJI (critical) | 코드·Mapper·yml/properties·DDL·테스트·문서 전부 | 이모지 금지. `quality:ignore` 로도 끌 수 없다 (pipeline-core §15) |
| MAPPER-DOC-FILE | Mapper XML 파일 머리 | `<mapper>` 위에 `<!-- 업무명 · 대상 테이블 · slice · (migration) AS-IS 원본 경로 -->` |
| MAPPER-DOC-STMT | 모든 select·insert·update·delete | 바로 위에 `<!-- 목적 · REQ ID · (migration) AS-IS statement id·의미차이 태그 -->` |

- Javadoc·주석·로그 메시지는 **한글**로 쓴다(`conventions.language`). 코드가 하는 일을 되풀이하지 말고 **왜·어떤 업무 규칙인지**를 적는다.
- 오탐으로 판단되면 해당 줄에 `// quality:ignore <규칙ID> — 사유` 를 달고 레포트에 적는다. 사유 없는 ignore 는 reviewer 가 지적한다.
- 개발을 마치면 보고 전에 `python tools/quality.py <target_dir> --files <바꾼 파일…>` 로 스스로 점검하고 0건(critical·major)으로 만든다.
- **주석은 사람이 읽을 설명만 쓴다.** 파이프라인 표지(JD·RR·OI 번호, AS-IS 파일:줄, `[의미차이:…]`, 에이전트 용어)는 납품 정리(9단계)가 지우는 대상이다.
  근거는 workspace 기록(판단 기록·매핑표·레포트)에 두고, 코드에는 업무 규칙과 이유만 한글로 짧게 쓴다.
  표의 "(slice: <id>)"·"AS-IS statement id·의미차이 태그" 도 같은 이유로 필요할 때만 쓴다. 9단계를 다시 돌리면 결국 지워진다.
  DDL COMMENT 는 컬럼 한글명과 짧은 설명만 쓴다. 경위·근거 서술은 쓰지 않는다.

### B-9. 실행 자원 설정 — 키가 없는 차이 (mode: migration)

TO-BE 설정에 키가 **없으면** 프레임워크 기본값이 AS-IS 값을 조용히 대체한다. 이 차이는 diff 에도 리뷰에도 보이지 않는다.
(실측: AS-IS 스케줄러는 작업군마다 여러 스레드(`pool-size`)였는데, TO-BE 배치에는 풀 키가 없어 Spring 기본 스레드 1개가 됐다.
외부 DB 무응답 한 건이 모든 배치를 멈췄고, 7단계 실프로세스 시험에서야 드러났다.
업로드 메모리 경계(AS-IS `maxInMemorySize`)와 DB 풀 크기도 대조 없이 정해졌다.)

- slice 나 골격이 스케줄러·실행기·DB 풀·시간 제한·업로드·세션을 만들거나 바꾸면 `knowledge/ASIS_RUNTIME_CONFIG.yaml` 에서 해당 RC 항목을 찾는다.
- 찾은 항목은 TO-BE 설정 키와 **프레임워크 기본값**(키가 없을 때의 실제 값)으로 대조하고 `python tools/runtime_config.py set` 으로 판정한다.
  - 같은 값이면 `same`.
  - 다른 값이면 `changed` 와 JD 를 남긴다.
  - 키 없이 기본값으로 충분하면 `default-ok` 와 기본값을 적는다. AS-IS 값과 다르면 JD 를 남긴다.
  - TO-BE 에 해당 구성 요소가 없으면 `n/a` 와 대체한 것을 적는다.
- 동시성 값(스레드 수·풀 크기)은 함께 따라오는 자원도 같이 본다. 예를 들어 스레드를 늘리면 작업당 연결 수 x 스레드 수가 DB 풀보다 작은지 확인한다.
- 게이트 `runtime-config` 가 2·3단계에서 미판정을 막는다.
- **파이프라인 밖에서 만든 모듈**(brownfield: 배치 분리 등)도 예외가 아니다. 그 모듈에 해당하는 AS-IS 설정 항목을 처음 다루는 slice 나 3단계에서 판정한다.

## C. 게이트 및 산출물

- 빌드 + 단위테스트 실행. 명령과 출력 요약을 레포트에 싣는다. 실패하면 고치고 다시 돌린다. 못 고치면 `blocked`.
- 백엔드 lint(대상 저장소에 설정이 있을 때만): `python tools/backend_lint.py detect <target_dir>` 로 Checkstyle·Spotless·PMD·SpotBugs 설정을 찾는다.
  있으면 나온 명령을 바꾼 모듈 범위(`-pl <모듈> -am` 등)로 돌려 `gates[]` 에 `kind: lint` 로 적는다. 바꾼 파일에서 나온 위반은 고친다.
  바꾼 파일과 무관한 기존 위반 때문에 종료 코드가 0 이 아니거나 도구를 내려받지 못해 돌릴 수 없으면 `gates` 가 아니라 `not_executed` 에 lint 사유를 적고 확인 필요 항목(OI)으로 올린다.
  설정이 없으면 돌리지 않고 새로 넣지도 않는다(도구 추가는 대상 저장소 소유자 결정). gate `backend-lint` 가 설정이 있는데 lint 기록도 사유도 없으면 막는다.
- 상품화 품질: `gate.py check` 의 `productization` 훅이 `repo.changed_files` 에 대해 §B-7 규칙을 점검한다. critical(콘솔 출력·민감정보 로깅)은 항상 차단, major 는 `pipeline.gate.productization: strict` 일 때 차단.
- 공용 파일 변경이 필요했던 것은 `workspace/<project>/reports/common-candidates.md` 에 누적 기록 (3단계 입력).
- 레포트 `workspace/<project>/reports/<ts>_stage2_<slice>_backend.md`: 만든 파일 목록, 테이블, API 표, 테스트 수/결과, 근거 부족, 공통 후보.
  끝에 `pa-meta` 블록(실행 명령·종료 코드·**테스트 개수**·git 실측·확인 필요 항목)을 붙이고 `python tools/gate.py check --stage 2 --slice <id>` 를 통과시킨다 (pipeline-core §9).
  테스트 개수는 `python tools/surefire_sum.py <target_dir>` 의 `<testcase>` 기준 — 필터가 0건 매칭이어도 종료 코드는 0 이다.
  테스트 게이트마다 `results` 에 결과 파일 glob(target_dir 기준, 예: `backend/build/test-results/test/*.xml`)을 적는다 —
  `gate.py` 의 `test-evidence` 가 그 파일의 `<testcase>` 를 직접 세어 기재값과 대조하고, 단계 시작 전에 만들어진 결과 파일(재사용)은 거부한다.
  **전체 회귀처럼 기존 실패가 섞인 실행**은 그 게이트에 `"baseline": "<기존 실패 목록 파일>"` 을 적는다 — 한 줄에 `클래스.메서드` 또는 `클래스`(클래스 전체),
  `#` 주석. 도구가 실패 testcase 를 목록과 대조해 **기준선 밖 새 실패만** 막는다(전부 통과가 아니라 "기준선보다 나빠지지 않았는가").
  기준선 파일은 실패 원인(이전 차수 기존 실패·구현 보류 spec·작업 환경)별 절로 나누고, 원인이 사라지면 그 절을 지운다.
  단 잠긴 spec 실패의 면제(gate `spec-lock`)는 기준선 파일이 아니라 잠금 매니페스트의 RR 대응과 요구서 상태로 판정한다(pipeline-core §18) -
  구현 보류 spec 을 기준선에만 적고 RR 대응이 없으면 `spec-lock` 이 막는다.
  **전체 회귀 결과는 실행 직후 사본을 뜬다**(`cp -p` 로 `workspace/<project>/reports/gate-evidence/<slice>_<회차>_<축>/`) 그리고 게이트 `results` 는 그 사본을 가리킨다 —
  같은 target 에서 다음 slice 작업이 테스트를 돌리면 `target/surefire-reports` 가 바뀌어 기재 건수와 실측이 어긋난다(실측: 다른 slice 의 Mapper 테스트가 여러 건을 더해 완료 게이트가 막혔다).
  **사본 뜨기는 maven 과 같은 `mvn_lock.py run` 명령 안에 넣는다**(`-- "cd server && ./mvnw ... ; cp -p ... "`). maven 이 끝나고 잠금을 놓은 뒤 따로 복사하면
  그 사이에 잠금을 받은 다른 회차가 같은 결과 파일을 덮는다(실측: 3시간 전체 회귀 뒤 잠금을 놓자마자 다른 RR 의 maven 이 XML 1개를 덮어 증거에서 빼야 했다).
  **사본은 이번 실행이 쓴 파일만 뜬다** - 실행 직전에 시각 표지 파일을 만들고 `[ "$f" -nt <표지> ]` 인 `TEST-*.xml` 만 복사한다. `-Dtest=` 로 일부만 돌려도
  `target/surefire-reports` 에는 앞선 다른 실행의 결과가 그대로 남아 있어 `TEST-*.xml` 통째 복사는 그것까지 담는다(실측: 묶음 회귀 사본에 앞선 실행 결과 77개가 섞여 개발 시험이 939건이 아니라 1,898건으로 세어졌고, gate `test-evidence` 의 '단계 시작 이전 결과 파일' 검사가 잡았다).
  **여러 RR 을 한 전체 회귀로 묶을 때는 묶은 RR 의 검토 지적 반영이 모두 끝난 뒤 시작한다** — 반영 전에 시작하면 그 RR 은 반영 회차 시작보다 오래된 결과라
  test-evidence 가 막고(결과가 단계 시작보다 이름) 전체 회귀를 다시 돌려야 한다(실측: 세 RR 묶음 4시간 회귀 중 한 RR 의 검토 반영이 돌아 그 RR 만 다음 회귀로 밀렸다).
  반영이 남은 RR 은 묶음에서 빼고 다음 회귀에 넣는다.
- **이 단계의 테스트로 도달할 수 없는 것**(서블릿·필터·파서 단계에서 먼저 갈리는 경로, 실제 프록시/브라우저가 있어야 하는 동작)은
  "확인함" 으로 적지 말고 확인 필요 항목으로 넘긴다: `python tools/gate.py oi new --stage 2 --slice <id> --kind unverified --severity <sev> --summary "…" --evidence "…" --target 5` (pipeline-core §11).
- 상태: `python tools/state.py set --stage 2 --slice <slice> --value done` (게이트 통과 시에만) 또는 `--value blocked --reason "<사유>"`.

## D. reviewer 체크리스트 (backend-reviewer 가 사용)

1. 계약 일치: `docs/api/<slice>.yaml` 의 경로·스키마·에러가 컨트롤러와 같은가.
2. 근거 일치: 구현된 규칙마다 REQ ID 또는 문서 근거가 있는가. 근거 없는 기능이 있는가.
3. 경계 준수: 남의 slice Mapper 직접 사용, 공용 파일 수정, 골격 규약 위반.
4. 데이터: (migration) 변환 slice 가 새 테이블을 만들지 않았는가 — CREATE TABLE 을 전수 보고 AS-IS ddl 대역의 같은 용도 테이블과 대조(gate `asis-table-reuse`). 마이그레이션이 재실행 가능하고 baseline 을 건드리지 않는가. 매핑표(migration)가 있는가 — 테이블·SQL·기능 매핑표 3종의 행이 100% 채워졌는가, 의미차이 판정에 근거가 있는가, `sqlSession`·`${}`·Oracle 대문자 별칭 잔존 0 인가. XML 주석 ↔ 매핑표 의미차이 결론 상충 없는가. 테스트 `@DisplayName` REQ 번호 ↔ brief §8 제목 대조. 옵션 포함 행(예 `includeDeleted`)을 구분할 컬럼이 행 DTO 에 있는가. 추적표의 테스트 ID 는 `python tools/check_test_ids.py <target_dir> docs/deliverables/mapping/<slice>-function-mapping.md` 로 전수 대조("인용 토큰 수" 가 문서의 인용 수와 비슷한지 먼저 확인 — 적으면 도구가 못 읽은 것). 계약의 401/403 같은 **같은 종류 누락**은 지적된 엔드포인트만이 아니라 그 계약의 전체 엔드포인트를 같은 기준으로 대조한다. `/refactor` 검토 시 RR `status`/`resolution_note` 가 작업 트리와 맞는지 대조. API 없는 공유 도메인 slice 도 기능 추적표(배정 FB 행)가 있는가.
5. 테스트: 규칙마다 테스트가 있는가. 비활성화된 테스트가 있는가. 요구사항을 다루는 테스트의 `@DisplayName` 에 REQ ID 가 있는가(8단계 추적표의 원천 — 없으면 끊긴 연결로 표시된다). 고정 시각(`Clock.fixed`, 상수 Instant)과 시스템 시계를 쓰는 검증기가 한 테스트에 섞여 있지 않은가(시간 폭탄).
6. 기본 보안: SQL 문자열 결합, 입력 미검증, 인증 누락 엔드포인트, 민감정보 로깅.
7. 컨벤션: `CONVENTIONS.md` 위반. 대상 저장소에 백엔드 lint 설정이 있으면(`python tools/backend_lint.py detect <target_dir>`) gates 의 `kind: lint` 실행 기록이 있는가, 바꾼 파일의 위반이 남지 않았는가.
6-1. 잠긴 spec: `python tools/spec_lock.py verify --slice <id>` 가 깨끗한가, spec 스위트 전체가 실행·통과했는가(gates `suite: spec`), developer 가 spec 을 우회하는 분기(테스트 프로파일 전용 코드 등)를 넣지 않았는가.
7-1. (migration) 공통 계약: `python tools/common_contract.py check --slice <id> --files <changed_files>` 결과 FAIL 0, 공통 요청(CR)으로 막힌 기능이 보고에 있는가, AS-IS 공통 호출이 계약의 `tobe` 로 바뀌었는가.
8. 상품화 품질(§B-7): `python tools/quality.py <target_dir> --files <changed_files>` 결과를 먼저 보고, 도구가 못 보는 것을 사람 눈으로 본다 —
   Javadoc 이 코드를 되풀이만 하는가(업무 규칙·REQ ID 가 없는가), 상태 변경 로그가 식별자 없이 "성공" 만 찍는가, 예외 로그에 예외 객체가 빠졌는가(스택 소실),
   로그 레벨이 맞는가(업무 예외를 `error` 로 찍어 경보를 오염시키지 않는가), `quality:ignore` 에 사유가 있는가, Mapper 주석의 REQ ID·AS-IS 경로가 실제와 맞는가.
9. **게이트 수치를 보고문이 아니라 원본으로 검증한다.** `target/surefire-reports/TEST-*.xml` 을 직접 파싱해
   `tests`·`failures` 를 세고, **파일 `mtime` 과 `<property name="spring.profiles.active">`** 로 "그 축을 정말 그때 돌렸는가" 를 본다.
   (실측: `real-db` 를 닫았다는 보고가 실제로는 1개 클래스만 MySQL 이고 나머지 9개는 전날 H2 실행분이었다 — mtime 으로 적발.)
   판별력 사본(`reports/discrimination/<slice>_<회차>/`)도 같은 방식으로 `failures`·실패 테스트 이름·`scope` 를 대조한다.
   `failures` 와 `errors` 는 따로 세고 합산해 비교한다.
10. **테스트가 무엇을 고정하는지 본다 — 단언 문구가 실제보다 강한 경우가 잦다.**
    `verify(..., atLeastOnce())` 는 호출 **수**를 고정하지 않고, 구현 집합에서 파생시킨 배열 단언은
    **집합에서 항목을 빼는 변경**을 같이 줄어들어 잡지 못한다(리터럴 앵커가 필요하다).
    "전수" 를 주장하는 검사는 우회 분기가 들어가 완화됐는지 본다.
11. **문구·javadoc·주석의 사실성도 검토 대상이다.**
    - 다른 계층의 존재를 전제하는 주석은 grep 으로 확인한다(없으면 그 주석을 근거로 완화한 제약만 남는다).
    - "이 검사가 빌드를 실패시킨다" 같은 단정은 그 검사의 **검출 한계**와 대조한다.
    - `@Component` 로 남는 1차 구현이 `@Primary` 교체 후에도 생성된다는 사실과, 로그·javadoc 이 "교체되면 사라진다" 고 적은 것이 모순되지 않는지 본다.
    - 사용자에게 나가는 문구가 **원인을 정확히** 말하는가(판정 불가를 "실행 파일로 판정되어" 로 알리는 식의 오도), 배포 상태를 알리지 않는가.
12. **공유 포트를 쓰는 쪽과 제공하는 쪽의 규약이 같은 말을 하는가.** 특히 트랜잭션 경계(전파·`readOnly`),
    파라미터의 의미(경로마다 다른 값을 넘기지 않는가), 부수효과 허용 여부. H2 는 `readOnly` 힌트를 무시하므로
    이 부류는 **모듈 테스트로는 보이지 않는다** — `real-db` 예약 여부를 확인한다.
13. **삭제된 테스트의 성질이 승계됐는지 이름 단위로 대조한다.**
    구조 변경으로 입력 경로를 없애면 "그 경로를 막던 단언" 도 함께 사라진다. 지운 5건 중 2건의 성질이
    어디에도 남지 않은 사례가 있다(행위자 위조 방지, 포트 레벨 입력 거부).
    회차 간 테스트 수 증감은 **삭제·신설 산식**으로 맞춰 본다.
14. **외부 호출이 DB 연결을 쥔 채 기다리지 않는가.** 트랜잭션 안·`afterCommit` 콜백 안의 메일·메신저·HTTP 호출을 grep 으로 찾고(§B-3),
    있으면 외부 지연을 흉내 낸 동시성 시험이 있는지 본다. 단위 시험은 풀 고갈을 보이지 않는다.
15. **설정 키가 "없어서" 바뀐 값이 없는가.** 바뀐 파일 중 설정(yml·properties·`@Configuration`·`@Enable*`)에 대해 다음을 확인한다(§B-9).
    - AS-IS 실행 자원 설정 인벤토리(`ASIS_RUNTIME_CONFIG`)의 해당 항목이 판정됐는가.
    - 판정한 프레임워크 기본값이 사실인가.
    - 예: `@EnableScheduling` 만 있고 풀 키가 없으면 스레드는 1개다.
    - 예: multipart 키가 없으면 메모리 경계는 0B 다.

## 공통 금지 — 이모지 (전역 규칙 · 예외 없음)

이 방법론으로 만드는 모든 산출물(소스 주석·로그 문구·Mapper 쿼리 주석·yml 주석·DDL `COMMENT`·테스트 이름·레포트·매핑표)에 이모지를 쓰지 않는다.
규칙 전문과 강제 장치는 `pipeline-core §15`. 이 문서의 규칙과 충돌하면 전역 규칙이 우선한다.
