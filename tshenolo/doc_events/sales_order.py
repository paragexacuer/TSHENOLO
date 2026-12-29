from tshenolo.service.surgicom import queue_response


def on_submit(doc, method=None):
	if doc.get("custom_surgicom_order"):
		queue_response(doc.custom_surgicom_order)
