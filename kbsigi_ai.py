import json
import os
from openai import OpenAI
from common import is_error_response, is_no_data_response

# AI 추천 모델 우선순위.
# 2026-11-24에 google/gemma-4-31b-it가 서비스 종료(EOL, 410 Gone)된 뒤로
# 5개 *_ai.json이 11월 25일자에 멈춰 있었다. 같은 일이 다시 조용히 반복되지 않도록
# 앞 모델이 실패하면 다음 모델로 자동 전환한다.
DEFAULT_AI_MODELS = [
	"nvidia/nemotron-3.5-lightning-30b-a3b",
	"minimaxai/minimax-m3.1-flash",
	"z-ai/glm-5.3-flash",
]


def _ai_models():
	"""NVIDIA_MODEL_CHAIN(쉼표 구분) 환경변수로 모델 순서를 바꿀 수 있다."""
	override = os.environ.get("NVIDIA_MODEL_CHAIN", "")
	models = [m.strip() for m in override.split(",") if m.strip()]
	return models or DEFAULT_AI_MODELS


def kbsigi_pick_with_ai(menu_json):
	output = {
		"template": {
			"outputs": [],
			"quickReplies": menu_json["template"]["quickReplies"]
		},
		"version": "2.0"
	}
	if is_error_response(menu_json):
		print(f"에러 발생. 잠시후 다시 시도해주세요.")
		output["template"]["outputs"].append({"textCard": {"title":"오류", "description": f"식단정보에 오류가 있습니다.\n잠시후 다시 시도해주세요."}})
		return output

	if is_no_data_response(menu_json):
		print(f"식단을 불러올 수 없습니다. 잠시후 다시 시도해주세요.")
		output["template"]["outputs"].append({"textCard": {"title":"오류", "description": f"등록된 식단정보가 없습니다.\n잠시후 다시 시도해주세요."}})
		return output
	recommend_meal = recommend_menu(menu_json)

	if 'error' in recommend_meal:
		print(f"{recommend_meal['error']}")
		output["template"]["outputs"].append({"textCard": {"title":"오류", "description": f"{recommend_meal['error']}"}})
		return output

	try:
		output_meal = [x for x in menu_json['template']['outputs'][0]['carousel']['items'] if recommend_meal['title'] == x['title']]

		if len(output_meal) == 0:
			print(f"추천 메뉴가 없습니다. {recommend_meal['title']}")
			output["template"]["outputs"].append({"textCard": {"title":"오류", "description": f"추천 메뉴를 고민하고 있습니다.\n잠시후 다시 시도해주세요."}})
			return output
		output_meal[0]["description"] = f"{recommend_meal['reason'].strip()}\n\n※ 위 내용은 생성형 AI를 통해 작성되었습니다."

		if 'thumbnail' in output_meal[0]:
			output["template"]["outputs"].append({"basicCard": output_meal[0]})
		else:
			output["template"]["outputs"].append({"textCard": output_meal[0]})
	except Exception as e:
		print(str(e))
		output["template"]["outputs"].append({"textCard": {"title":"오류", "description": f"API 호출 또는 처리 중 오류가 발생했습니다: {str(e)}.\n잠시후 다시 시도해주세요."}})
		return output

	return output


def recommend_menu(menu_json):
	try:
		menu_outputs = menu_json['template']['outputs'][0]['carousel']

		client = OpenAI(
			base_url="https://integrate.api.nvidia.com/v1",
			api_key=os.environ.get("NVIDIA_API_KEY")
		)

	except Exception as e:
		print(str(e))
		return {"error": f"{str(e)}"}

	prompt = """
	주어진 구내식당 메뉴 데이터에서 점심 식사로 메인 식단 하나를 추천하세요.
	제약 조건:
	1. '샐러드바', '밀박스', '샌드위치' 등 가벼운 식사류는 완전히 제외하고, 정식 메인 메뉴 중에서만 1개를 선택해야 합니다.
	2. 추천 식단의 이름(title), 추천 이유(reason)를 포함해야 합니다.
	3. 추천 식단의 이름(title)은 반드시 주어진 구내식당 메뉴 목록 입력 데이터의 title 중에서 선택하시오. 
	4. 추천 이유(reason)는 제공된 날짜, 칼로리, 영양 성분, 메뉴 구성 등을 바탕으로 두 문장 이내로 한국어로 작성하세요.
	5. 한 문장이 끝나면 개행문자를 포함하고 다음 문장을 작성하세요.
	6. 반드시 제공된 recommend_meal 함수를 호출하여 결과를 전달해야 합니다.
	"""

	tools = [{
		"type": "function",
		"function": {
			"name": "recommend_meal",
			"description": "조건에 맞는 메인 식단을 추천하고 추천 이유를 반환합니다.",
			"parameters": {
				"type": "object",
				"properties": {
					"title": {"type": "string"},
					"reason": {"type": "string"}
				},
				"required": ["title", "reason"]
			}
		}
	}]

	messages = [
		{"role": "system", "content": prompt},
		{"role": "user", "content": json.dumps(menu_outputs, ensure_ascii=False)}
	]

	last_error = "추천 모델을 찾지 못했습니다."
	for model in _ai_models():
		try:
			completion = client.chat.completions.create(
				model=model,
				messages=messages,
				tools=tools,
				tool_choice={"type": "function", "function": {"name": "recommend_meal"}},
				temperature=1,
				top_p=1,
				max_tokens=4096,
				stream=False
			)
		except Exception as e:
			last_error = f"{model}: {str(e)}"
			print(f"[AI] 모델 호출 실패 - {last_error}")
			continue

		if not completion.choices or not completion.choices[0].message.tool_calls:
			last_error = f"{model}: 추천 함수를 호출하지 않았습니다."
			print(f"[AI] {last_error}")
			continue

		try:
			picked = json.loads(completion.choices[0].message.tool_calls[0].function.arguments)
		except json.JSONDecodeError:
			last_error = f"{model}: 응답을 JSON으로 변환하지 못했습니다."
			print(f"[AI] {last_error}")
			continue

		print(f"[AI] {model} 추천 완료 - {picked.get('title')}")
		return picked

	print(f"[AI] 모든 모델 실패 - {last_error}")
	print(f"::warning::AI 추천 실패 - {last_error}")
	return {"error": "추천 메뉴 선택에 문제가 발생했습니다.\n잠시후 다시 시도해주세요."}
